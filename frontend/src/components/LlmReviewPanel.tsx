import { useState } from "react";
import {
  Alert, Button, Card, Descriptions, Empty, Skeleton, Space, Table, Tag, Timeline, Tooltip, Typography,
} from "antd";
import { BulbOutlined, ReloadOutlined, RobotOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, apiErrorMessage } from "../api/client";
import { notify } from "../api/notify";
import { useSession } from "../store/session";
import { fmtTime } from "../utils/format";

const CONCLUSION_LABEL: Record<string, string> = {
  confirmed_fraud: "确认违规",
  false_positive: "误判，予以放行",
  insufficient: "证据不足，转观察",
  need_more_info: "需补充材料",
};

const ACTION_LABEL: Record<string, string> = {
  pass_action: "放行本次业务动作", reject_action: "拒绝本次业务动作", cancel_order: "取消未支付订单",
  reject_refund: "驳回退款申请", approve_refund: "通过退款申请", blacklist_user: "拉黑账号",
  ban_device: "封禁设备", blacklist_ip: "拉黑 IP", blacklist_address: "拉黑地址",
  blacklist_phone: "拉黑手机号", revoke_coupon: "追回优惠券", freeze_account: "冻结登录",
};

interface LlmResult {
  summary: string;
  suspiciousPoints: { point: string; evidenceRef: string }[];
  uncertainPoints: { point: string; reason: string }[];
  suggestedConclusion: string;
  suggestedActions: { actionType: string; rationale: string }[];
  confidence: number;
}

interface LlmReviewRecord {
  id: number;
  status: string;
  model: string;
  promptVersion: string;
  response: LlmResult | Record<string, never>;
  error: string | null;
  usage: Record<string, number>;
  durationMs: number;
  requestedBy: string;
  createdAt: string;
}

const STATUS_TAG: Record<string, { color: string; label: string }> = {
  success: { color: "green", label: "调用成功" },
  not_configured: { color: "default", label: "未配置" },
  timeout: { color: "orange", label: "调用超时" },
  rate_limited: { color: "orange", label: "服务限流" },
  invalid_output: { color: "volcano", label: "返回格式非法" },
  error: { color: "red", label: "调用失败" },
};

function ResultView({ result, meta }: { result: LlmResult; meta: LlmReviewRecord }) {
  const conf = Number(result.confidence ?? 0);
  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <Alert
        type="info" showIcon icon={<RobotOutlined />}
        message="LLM 结论仅为辅助研判，不参与放行/拒绝判定，也不会自动执行任何处置动作"
        description={`模型 ${meta.model} · 提示词版本 ${meta.promptVersion} · 耗时 ${meta.durationMs} ms · 调用人 ${meta.requestedBy}`}
      />

      <Descriptions size="small" column={3} bordered>
        <Descriptions.Item label="建议结论">
          <Tag color={result.suggestedConclusion === "confirmed_fraud" ? "red" : "blue"}>
            {CONCLUSION_LABEL[result.suggestedConclusion] ?? result.suggestedConclusion}
          </Tag>
        </Descriptions.Item>
        <Descriptions.Item label="把握程度">
          <Tag color={conf >= 0.8 ? "green" : conf >= 0.6 ? "orange" : "default"}>
            {(conf * 100).toFixed(0)}%
          </Tag>
          {conf < 0.6 && <span style={{ color: "#8c8c8c", fontSize: 12 }}>（把握不足，建议人工补充核查）</span>}
        </Descriptions.Item>
        <Descriptions.Item label="Token 用量">
          <span className="mono">
            {meta.usage?.prompt_tokens ?? "-"} / {meta.usage?.completion_tokens ?? "-"} / {meta.usage?.total_tokens ?? "-"}
          </span>
        </Descriptions.Item>
      </Descriptions>

      <Card size="small" title="案情摘要">
        <Typography.Paragraph style={{ marginBottom: 0 }}>{result.summary}</Typography.Paragraph>
      </Card>

      <Card size="small" title={`疑点（逐条可回溯到证据） ${result.suspiciousPoints?.length ?? 0} 条`}>
        {(result.suspiciousPoints ?? []).length === 0 ? (
          <Empty description="未提出具体疑点" />
        ) : (
          <Timeline
            items={(result.suspiciousPoints ?? []).map((p, i) => ({
              color: "red",
              children: (
                <div>
                  <div>{p.point}</div>
                  <Tooltip title="该疑点引用的证据字段路径">
                    <Tag className="mono" style={{ marginTop: 4 }}>{p.evidenceRef}</Tag>
                  </Tooltip>
                </div>
              ),
            }))}
          />
        )}
      </Card>

      <Card size="small" title={`无法从证据确认的推断 ${result.uncertainPoints?.length ?? 0} 条`}>
        {(result.uncertainPoints ?? []).length === 0 ? (
          <Empty description="没有不确定项" />
        ) : (
          <Table
            rowKey={(_r, i) => String(i)}
            size="small" pagination={false}
            dataSource={result.uncertainPoints ?? []}
            columns={[
              { title: "不确定的推断", dataIndex: "point" },
              { title: "缺失的信息", dataIndex: "reason", width: 320 },
            ]}
          />
        )}
      </Card>

      <Card size="small" title="建议动作（仅供人工参考，需在下方处置区自行确认后执行）">
        {(result.suggestedActions ?? []).length === 0 ? (
          <Empty description="未给出动作建议" />
        ) : (
          <Table
            rowKey={(_r, i) => String(i)}
            size="small" pagination={false}
            dataSource={result.suggestedActions ?? []}
            columns={[
              {
                title: "动作", dataIndex: "actionType", width: 200,
                render: (v: string) =>
                  ACTION_LABEL[v]
                    ? <Tag color="blue">{ACTION_LABEL[v]}</Tag>
                    : <Tooltip title="该动作编码不在系统支持范围内，无法被执行"><Tag color="red">{v}（不支持）</Tag></Tooltip>,
              },
              { title: "依据", dataIndex: "rationale" },
            ]}
          />
        )}
      </Card>
    </Space>
  );
}

export default function LlmReviewPanel({ caseNo }: { caseNo: string }) {
  const canUse = useSession((s) => s.can("llm:use"));
  const queryClient = useQueryClient();
  const [latest, setLatest] = useState<LlmReviewRecord | null>(null);
  const [error, setError] = useState<string | null>(null);

  const history = useQuery({
    queryKey: ["llm-reviews", caseNo],
    enabled: canUse,
    queryFn: async () => (await api.get(`/cases/${caseNo}/llm-reviews`)).data,
  });

  const run = useMutation({
    mutationFn: async () => (await api.post(`/cases/${caseNo}/llm-review`, {}, { timeout: 120000 })).data,
    onSuccess: (d: LlmReviewRecord & { result: LlmResult }) => {
      setLatest({ ...d, response: d.result } as LlmReviewRecord);
      setError(null);
      notify.success("LLM 辅助研判完成");
      history.refetch();
      queryClient.invalidateQueries({ queryKey: ["llm-reviews", caseNo] });
    },
    onError: (e) => {
      const code = (e as { response?: { data?: { error?: { code?: string } } } })?.response?.data?.error?.code;
      const msg =
        code === "LLM_NOT_CONFIGURED"
          ? "LLM 辅助研判未配置：请在 .env 中设置 LLM_ENABLED=true 与 LLM_API_KEY（本系统不会用本地模型或模板替代真实调用）"
          : apiErrorMessage(e);
      setError(msg);
      setLatest(null);
      history.refetch();
    },
  });

  if (!canUse) {
    return <Alert type="warning" showIcon message="当前角色无 LLM 辅助研判权限（llm:use）" />;
  }

  const items: LlmReviewRecord[] = history.data?.items ?? [];
  const shown = latest ?? items.find((i) => i.status === "success") ?? null;

  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <Space wrap>
        <Button
          type="primary" icon={<BulbOutlined />} loading={run.isPending}
          onClick={() => run.mutate()}
        >
          {run.isPending ? "正在调用远程模型…" : "生成 LLM 辅助研判"}
        </Button>
        <Button icon={<ReloadOutlined />} onClick={() => history.refetch()}>刷新历史</Button>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          真实远程调用，通常需要 10-40 秒；输入会按必要性裁剪并脱敏，不发送 API Key 与无关个人资料。
        </Typography.Text>
      </Space>

      {run.isPending && (
        <Card size="small">
          <Skeleton active paragraph={{ rows: 5 }} />
          <div style={{ color: "#8c8c8c", fontSize: 12, marginTop: 8 }}>
            正在调用远程模型进行研判，请勿关闭页面…
          </div>
        </Card>
      )}

      {error && (
        <Alert
          type="error" showIcon message="LLM 调用失败" description={error}
          action={
            <Button size="small" onClick={() => run.mutate()}>重试</Button>
          }
        />
      )}

      {!run.isPending && shown && shown.status === "success" && shown.response && (
        <ResultView result={shown.response as LlmResult} meta={shown} />
      )}

      {!run.isPending && !error && shown && shown.status !== "success" && (
        <Alert
          type="warning" showIcon
          message={`最近一次调用未成功：${STATUS_TAG[shown.status]?.label ?? shown.status}`}
          description={shown.error || "调用未返回可用结果，可点击上方按钮重试。"}
        />
      )}

      {!run.isPending && !shown && !error && (
        <Alert
          type="info" showIcon icon={<RobotOutlined />}
          message="尚未对该案件发起 LLM 辅助研判"
          description="点击上方按钮，将基于本案件已冻结的证据（规则命中、特征快照、名单证据、模型解释、实时画像统计）调用远程大模型生成研判摘要与疑点提示。"
        />
      )}

      <Card size="small" title={`研判历史 ${items.length} 次`}>
        {history.isLoading && <Skeleton active paragraph={{ rows: 2 }} />}
        {history.error && <Alert type="error" showIcon message={apiErrorMessage(history.error)} />}
        {!history.isLoading && items.length === 0 && <Empty description="还没有调用记录" />}
        {items.length > 0 && (
          <Table
            rowKey="id" size="small" pagination={{ pageSize: 5 }}
            dataSource={items}
            onRow={(r) => ({ onClick: () => { setLatest(r); setError(null); }, style: { cursor: "pointer" } })}
            columns={[
              { title: "时间", dataIndex: "createdAt", width: 170, render: fmtTime },
              {
                title: "状态", dataIndex: "status", width: 110,
                render: (v: string) => <Tag color={STATUS_TAG[v]?.color ?? "default"}>{STATUS_TAG[v]?.label ?? v}</Tag>,
              },
              { title: "模型", dataIndex: "model", width: 190, render: (v: string) => <span className="mono">{v}</span> },
              { title: "耗时", dataIndex: "durationMs", width: 90, render: (v: number) => `${v} ms` },
              { title: "调用人", dataIndex: "requestedBy", width: 130 },
              {
                title: "结论 / 错误", render: (_: unknown, r: LlmReviewRecord) =>
                  r.status === "success"
                    ? <Tag>{CONCLUSION_LABEL[(r.response as LlmResult)?.suggestedConclusion] ?? "-"}</Tag>
                    : <span style={{ color: "#cf1322", fontSize: 12 }}>{(r.error || "").slice(0, 60)}</span>,
              },
            ]}
          />
        )}
      </Card>
    </Space>
  );
}
