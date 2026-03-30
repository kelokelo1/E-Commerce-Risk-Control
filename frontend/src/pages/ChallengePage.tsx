import { useState } from "react";
import {
  Alert, Button, Card, Descriptions, Empty, Form, Input, Modal, Select, Skeleton, Space, Table, Tag, Tooltip, Typography,
} from "antd";
import { CheckCircleOutlined, MailOutlined, ReloadOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import dayjs from "dayjs";
import { api, apiErrorMessage } from "../api/client";
import { notify } from "../api/notify";
import { useSession } from "../store/session";
import { DecisionTag, RiskLevelTag, StatusTag } from "../components/DecisionTag";
import type { ChallengeInfo } from "../types";
import { fmtTime } from "../utils/format";

const CHALLENGE_STATUS_LABEL: Record<string, string> = {
  pending: "待验证", verified: "验证通过", failed: "验证失败", expired: "已超时", cancelled: "已取消",
};

export default function ChallengePage() {
  const qc = useQueryClient();
  const canRead = useSession((s) => s.can("case:read"));
  const [status, setStatus] = useState<string | undefined>();
  const [verifying, setVerifying] = useState<ChallengeInfo | null>(null);
  const [result, setResult] = useState<any>(null);
  const [form] = Form.useForm();

  const list = useQuery({
    queryKey: ["challenges", status],
    enabled: canRead,
    queryFn: async () => (await api.get("/challenges", { params: { status, limit: 100 } })).data,
  });

  const verify = useMutation({
    mutationFn: async (v: { userId: string; otp: string }) =>
      (await api.post("/challenges/verify", { challengeId: verifying!.challengeId, otp: v.otp, userId: v.userId })).data,
    onSuccess: (d) => {
      setResult(d);
      notify.success("验证通过，已执行受控复核");
      list.refetch();
      qc.invalidateQueries({ queryKey: ["cases"] });
    },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  if (!canRead) {
    return <Alert type="error" showIcon message="当前角色无二次验证查看权限（case:read）" />;
  }

  const items: ChallengeInfo[] = list.data?.items ?? [];
  const pending = items.filter((i) => i.status === "pending");

  return (
    <div>
      <h2 className="page-title">二次验证（Challenge）管理</h2>
      <div className="page-desc">
        中风险事件触发二次验证时，系统生成一次性凭据并通过本机 Mailpit 投递验证码邮件。
        挑战绑定「用户 + 事件 + 业务动作 + 一次性凭据」，验证码仅存哈希，支持过期、重放与跨用户提交防护。
      </div>

      <Alert
        type="info" showIcon icon={<MailOutlined />} style={{ marginBottom: 12 }}
        message="验证码邮件投递到本机 Mailpit"
        description={
          <span>
            打开 <a href="http://localhost:8025" target="_blank" rel="noreferrer">http://localhost:8025</a> 查看验证码邮件（收件人为该用户档案邮箱）。
            若邮件通道关闭，接口会返回明确的投递失败状态，不会伪装成功。
          </span>
        }
      />

      {pending.length > 0 && (
        <Alert
          type="warning" showIcon style={{ marginBottom: 12 }}
          message={`当前有 ${pending.length} 个挑战处于待验证状态`}
          description={`最早到期时间：${fmtTime(pending.map((p) => p.expiresAt).sort()[0])}。超时未验证的挑战会被后台清扫为 expired，并按策略配置转人工审核。`}
        />
      )}

      <Card
        size="small"
        title="挑战列表"
        extra={
          <Space>
            <Select
              allowClear size="small" placeholder="按状态筛选" style={{ width: 150 }}
              value={status} onChange={setStatus}
              options={Object.entries(CHALLENGE_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
            />
            <Button size="small" icon={<ReloadOutlined />} onClick={() => list.refetch()}>刷新</Button>
          </Space>
        }
      >
        {list.isLoading && <Skeleton active />}
        {list.error && <Alert type="error" showIcon message="挑战列表加载失败" description={apiErrorMessage(list.error)} />}
        {!list.isLoading && items.length === 0 && <Empty description="没有符合条件的挑战" />}
        {items.length > 0 && (
          <Table<ChallengeInfo>
            rowKey="challengeId" size="small" dataSource={items} pagination={{ pageSize: 15 }}
            columns={[
              { title: "挑战编号", dataIndex: "challengeId", width: 200, render: (v: string) => <span className="mono">{v}</span> },
              { title: "用户", dataIndex: "userId", width: 130 },
              { title: "事件编号", dataIndex: "eventId", width: 190, render: (v: string) => <span className="mono">{v}</span> },
              { title: "投递目标", dataIndex: "maskedTarget", width: 180 },
              { title: "状态", dataIndex: "status", width: 100, render: (v: string) => <StatusTag value={v} labels={CHALLENGE_STATUS_LABEL} /> },
              {
                title: "尝试次数", width: 110,
                render: (_: unknown, r) => <span className="mono">{r.attempts}/{r.maxAttempts}（剩 {r.attemptsLeft}）</span>,
              },
              { title: "验证方式", dataIndex: "method", width: 100, render: () => <Tag>邮件验证码</Tag> },
              {
                title: "到期时间", dataIndex: "expiresAt", width: 190,
                render: (v: string, r) => {
                  const left = dayjs(v).diff(dayjs(), "second");
                  const expired = left <= 0 || r.status !== "pending";
                  return (
                    <span>
                      {fmtTime(v)}
                      {!expired && <Tag color="orange" style={{ marginLeft: 6 }}>剩 {Math.floor(left / 60)} 分 {left % 60} 秒</Tag>}
                    </span>
                  );
                },
              },
              { title: "轮次", dataIndex: "challengeRound", width: 60 },
              {
                title: "复核结果", dataIndex: "resolution", width: 110,
                render: (v: string | null) => v ? <DecisionTag value={v} /> : "-",
              },
              {
                title: "操作", width: 100, fixed: "right",
                render: (_: unknown, r) => (
                  <Tooltip title={r.status === "pending" ? "" : "挑战已结束，不能再次提交"}>
                    <Button
                      size="small" type="link" icon={<CheckCircleOutlined />}
                      disabled={r.status !== "pending"}
                      onClick={() => { setResult(null); setVerifying(r); form.setFieldsValue({ userId: r.userId, otp: "" }); }}
                    >
                      验证
                    </Button>
                  </Tooltip>
                ),
              },
            ]}
          />
        )}
      </Card>

      <Modal
        open={!!verifying} title="提交一次性验证码" width={760}
        onCancel={() => { setVerifying(null); setResult(null); }}
        footer={null} destroyOnHidden
      >
        {verifying && (
          <div>
            <Descriptions size="small" column={2} bordered style={{ marginBottom: 12 }}>
              <Descriptions.Item label="挑战编号"><span className="mono">{verifying.challengeId}</span></Descriptions.Item>
              <Descriptions.Item label="绑定事件"><span className="mono">{verifying.eventId}</span></Descriptions.Item>
              <Descriptions.Item label="投递目标">{verifying.maskedTarget}</Descriptions.Item>
              <Descriptions.Item label="到期时间">{fmtTime(verifying.expiresAt)}</Descriptions.Item>
            </Descriptions>
            <Form form={form} layout="vertical" onFinish={(v) => verify.mutate(v)}>
              <Form.Item
                name="userId" label="被验证用户编号" rules={[{ required: true, message: "必须显式指定被验证用户" }]}
                tooltip="服务端会校验挑战归属；提交与挑战不匹配的用户会被拒绝（跨用户提交防护）"
              >
                <Input />
              </Form.Item>
              <Form.Item name="otp" label="验证码（6 位数字）" rules={[{ required: true, len: 6, message: "请输入 6 位验证码" }]}>
                <Input maxLength={6} className="mono" style={{ letterSpacing: 6, fontSize: 18 }} />
              </Form.Item>
              <Button type="primary" htmlType="submit" loading={verify.isPending}>提交验证</Button>
            </Form>
          </div>
        )}

        {result && (
          <Card size="small" style={{ marginTop: 16, background: "#fafafa" }} title="受控复核结果">
            <Space size={20} wrap style={{ marginBottom: 8 }}>
              <div>
                <div style={{ color: "#8c8c8c", fontSize: 12 }}>复核结论</div>
                <div style={{ fontSize: 18 }}><DecisionTag value={result.recheck?.decision} /></div>
              </div>
              <div>
                <div style={{ color: "#8c8c8c", fontSize: 12 }}>风险等级</div>
                <div><RiskLevelTag value={result.recheck?.riskLevel} /></div>
              </div>
              <div>
                <div style={{ color: "#8c8c8c", fontSize: 12 }}>复核分值</div>
                <div style={{ fontSize: 18, fontWeight: 600 }}>{result.recheck?.finalScore}</div>
              </div>
              <div>
                <div style={{ color: "#8c8c8c", fontSize: 12 }}>评分来源</div>
                <div className="mono">{result.recheck?.scoreSource}</div>
              </div>
            </Space>
            <Alert type="info" showIcon style={{ marginBottom: 8 }} message={result.recheck?.note} />
            {result.recheck?.resolvedRules?.length > 0 && (
              <div style={{ marginBottom: 8 }}>
                <Typography.Text strong>已解除的身份不确定性规则</Typography.Text>
                <div style={{ marginTop: 4 }}>
                  {result.recheck.resolvedRules.map((r: any) => (
                    <Tag color="green" key={r.code} className="mono">{r.code}（-{r.score}）</Tag>
                  ))}
                </div>
              </div>
            )}
            {result.recheck?.retainedRuleHits?.length > 0 && (
              <div style={{ marginBottom: 8 }}>
                <Typography.Text strong>仍然保留的风险证据</Typography.Text>
                <Table
                  rowKey="code" size="small" pagination={false} style={{ marginTop: 4 }}
                  dataSource={result.recheck.retainedRuleHits}
                  columns={[
                    { title: "规则", dataIndex: "code", render: (v: string) => <span className="mono">{v}</span> },
                    { title: "名称", dataIndex: "name" },
                    { title: "分值", dataIndex: "score", width: 70 },
                  ]}
                />
              </div>
            )}
            <Descriptions size="small" column={1} bordered>
              <Descriptions.Item label="业务结果">
                {result.recheck?.businessOutcome?.caseNo
                  ? `已转人工审核/拦截，生成案件 ${result.recheck.businessOutcome.caseNo}`
                  : result.recheck?.businessOutcome?.detail?.note || "业务动作已按复核结论执行"}
              </Descriptions.Item>
              <Descriptions.Item label="复核决策编号"><span className="mono">{result.finalDecisionId}</span></Descriptions.Item>
            </Descriptions>
          </Card>
        )}
      </Modal>
    </div>
  );
}
