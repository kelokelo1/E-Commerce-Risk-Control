import { useMemo, useState } from "react";
import {
  Alert, Button, Card, Col, Collapse, Descriptions, Form, Input, InputNumber, Modal, Row, Select, Skeleton, Space, Switch, Table, Tabs, Tag, Tooltip, Typography, Upload,
} from "antd";
import { DownloadOutlined, PlusOutlined, ReloadOutlined, RollbackOutlined, SaveOutlined, UploadOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, apiErrorMessage } from "../api/client";
import { notify } from "../api/notify";
import { useSession } from "../store/session";
import { DecisionTag, SeverityTag } from "../components/DecisionTag";
import ConditionBuilder, { type ConditionField, type ConditionNode } from "../components/ConditionBuilder";
import { EVENT_TYPE_LABEL, LIST_TYPE_LABEL, ENTITY_TYPE_LABEL, type Rule } from "../types";
import { fmtTime } from "../utils/format";

const SEVERITIES = [
  { value: "low", label: "低" },
  { value: "medium", label: "中" },
  { value: "high", label: "高" },
  { value: "critical", label: "严重" },
];

const SCENARIOS = [
  { value: "all", label: "全部场景" },
  ...Object.entries(EVENT_TYPE_LABEL).map(([value, label]) => ({ value, label })),
];

interface Metadata {
  logicOperators: string[];
  comparisonOperators: { value: string; symbol: string }[];
  featureFields: ConditionField[];
  eventFields: { name: string; label: string; valueType: string; values?: string[] }[];
  featureDictionaryVersion: string;
  scenarios: { value: string; label: string }[];
  severities: string[];
}

interface RuleEditState {
  open: boolean;
  rule: Partial<Rule> | null;
  condition: ConditionNode;
}

export default function StrategyPage() {
  const qc = useQueryClient();
  const canWrite = useSession((s) => s.can("rule:write"));
  const canPublish = useSession((s) => s.can("rule:publish"));
  const canListWrite = useSession((s) => s.can("list:write"));

  const meta = useQuery({
    queryKey: ["strategy-metadata"],
    queryFn: async () => (await api.get<Metadata>("/strategy/metadata")).data,
  });
  const active = useQuery({
    queryKey: ["strategy-active"],
    queryFn: async () => (await api.get("/strategy/active")).data,
  });
  const versions = useQuery({
    queryKey: ["strategy-versions"],
    queryFn: async () => (await api.get("/strategy/versions")).data,
  });
  const dict = useQuery({
    queryKey: ["feature-dictionary"],
    queryFn: async () => (await api.get("/metrics/feature-dictionary")).data,
  });

  const fields: ConditionField[] = useMemo(() => {
    const f = (meta.data?.featureFields ?? []).map((x) => ({ ...x }));
    const e = (meta.data?.eventFields ?? []).map((x) => ({
      name: x.name, label: `[事件] ${x.label}`, valueType: x.valueType, entity: "event", window: null,
      ...(x.values ? { values: x.values } : {}),
    })) as ConditionField[];
    return [...e, ...f];
  }, [meta.data]);

  return (
    <div>
      <h2 className="page-title">策略与规则配置</h2>
      <div className="page-desc">
        维护风控规则集、策略版本与多维名单库。规则的发布、启停、回滚与名单变更全部记入审计。
      </div>

      <Tabs
        items={[
          { key: "rules", label: "风控规则", children: <RulesTab fields={fields} canWrite={canWrite} /> },
          { key: "versions", label: "策略版本", children: <VersionsTab canPublish={canPublish} active={active.data} versions={versions.data} /> },
          { key: "lists", label: "名单库", children: <ListsTab canWrite={canListWrite} /> },
          { key: "dict", label: "特征字典", children: <DictionaryTab data={dict.data} loading={dict.isLoading} error={dict.error} /> },
        ]}
      />
    </div>
  );
}

/* ------------------------------------------------------------------ 规则 */
function RulesTab({ fields, canWrite }: { fields: ConditionField[]; canWrite: boolean }) {
  const qc = useQueryClient();
  const [scenario, setScenario] = useState<string | undefined>();
  const [keyword, setKeyword] = useState("");
  const [edit, setEdit] = useState<RuleEditState>({ open: false, rule: null, condition: { op: "AND", children: [] } });
  const [revisionsFor, setRevisionsFor] = useState<Rule | null>(null);

  const list = useQuery({
    queryKey: ["rules", scenario, keyword],
    queryFn: async () =>
      (await api.get("/strategy/rules", { params: { scenario, keyword: keyword || undefined } })).data,
  });

  const revisions = useQuery({
    queryKey: ["rule-revisions", revisionsFor?.id],
    enabled: !!revisionsFor,
    queryFn: async () => (await api.get(`/strategy/rules/${revisionsFor!.id}/revisions`)).data,
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["rules"] });
    qc.invalidateQueries({ queryKey: ["strategy-versions"] });
  };

  const save = useMutation({
    mutationFn: async (payload: Record<string, unknown>) =>
      edit.rule?.id
        ? (await api.put(`/strategy/rules/${edit.rule.id}`, payload)).data
        : (await api.post("/strategy/rules", payload)).data,
    onSuccess: () => {
      notify.success(edit.rule?.id ? "规则已更新（需重新发布策略版本后对线上生效）" : "规则已创建（需发布策略版本后生效）");
      setEdit({ open: false, rule: null, condition: { op: "AND", children: [] } });
      invalidate();
    },
    onError: (e) => {
      const detail = (e as { response?: { data?: { error?: { detail?: unknown } } } })?.response?.data?.error?.detail;
      if (Array.isArray(detail)) {
        Modal.error({
          title: "规则校验未通过",
          width: 640,
          content: (
            <ul style={{ paddingLeft: 18 }}>
              {detail.map((d, i) => (
                <li key={i} className="mono">{String((d as { field?: string }).field || "")}：{String((d as { msg?: string }).msg || JSON.stringify(d))}</li>
              ))}
            </ul>
          ),
        });
      } else {
        notify.error(apiErrorMessage(e));
      }
    },
  });

  const toggle = useMutation({
    mutationFn: async ({ id, enabled }: { id: number; enabled: boolean }) =>
      api.post(`/strategy/rules/${id}/toggle`, null, { params: { enabled, reason: enabled ? "策略师启用规则" : "策略师停用规则" } }),
    onSuccess: () => { notify.success("规则状态已更新"); invalidate(); },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  const retire = useMutation({
    mutationFn: async ({ id, reason }: { id: number; reason: string }) =>
      api.post(`/strategy/rules/${id}/retire`, null, { params: { reason } }),
    onSuccess: () => { notify.success("规则已退役，历史决策引用的版本仍保留"); invalidate(); },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  const [form] = Form.useForm();

  const openEdit = (rule?: Rule) => {
    const base = rule
      ? {
          code: rule.code, name: rule.name, scenario: rule.scenario, score: rule.score,
          severity: rule.severity, priority: rule.priority, enabled: rule.enabled,
          challengeResolvable: rule.challengeResolvable, description: rule.description,
        }
      : {
          code: "", name: "", scenario: "all", score: 10, severity: "medium",
          priority: 100, enabled: true, challengeResolvable: false, description: "",
        };
    form.setFieldsValue(base);
    setEdit({
      open: true,
      rule: rule ? { ...rule } : null,
      condition: rule?.condition ?? { op: "AND", children: [] },
    });
  };

  const submit = async () => {
    let values: Record<string, unknown>;
    try {
      values = await form.validateFields();
    } catch {
      return;
    }
    if (!edit.condition || (!edit.condition.op && !edit.condition.field)) {
      notify.warning("请至少配置一个触发条件");
      return;
    }
    save.mutate({ ...values, condition: edit.condition });
  };

  return (
    <Card>
      <Space style={{ marginBottom: 12 }} wrap>
        <Select
          allowClear placeholder="按场景筛选" style={{ width: 180 }} value={scenario}
          onChange={setScenario} options={SCENARIOS}
        />
        <Input.Search placeholder="规则编码 / 名称" style={{ width: 240 }} onSearch={setKeyword} allowClear />
        <Button icon={<ReloadOutlined />} onClick={() => list.refetch()}>刷新</Button>
        <Tooltip title={canWrite ? "" : "当前角色无规则编辑权限（rule:write）"}>
          <Button type="primary" icon={<PlusOutlined />} disabled={!canWrite} onClick={() => openEdit()}>
            新建规则
          </Button>
        </Tooltip>
        <span style={{ color: "#8c8c8c", fontSize: 12 }}>
          共 {list.data?.total ?? 0} 条启用规则参与当前策略
        </span>
      </Space>

      {list.isLoading && <Skeleton active />}
      {list.error && <Alert type="error" showIcon message="规则加载失败" description={apiErrorMessage(list.error)} />}
      {list.data && (
        <Table<Rule>
          rowKey="id" size="small" dataSource={list.data.items} pagination={{ pageSize: 15 }}
          scroll={{ x: 1400 }}
          columns={[
            { title: "规则编码", dataIndex: "code", width: 190, render: (v) => <span className="mono">{v}</span> },
            { title: "名称", dataIndex: "name", width: 200 },
            { title: "场景", dataIndex: "scenario", width: 110, render: (v) => v === "all" ? <Tag>全部场景</Tag> : <Tag color="blue">{EVENT_TYPE_LABEL[v] || v}</Tag> },
            { title: "分值", dataIndex: "score", width: 70, sorter: (a, b) => a.score - b.score },
            { title: "级别", dataIndex: "severity", width: 90, render: (v) => <SeverityTag value={v} /> },
            { title: "优先级", dataIndex: "priority", width: 80 },
            {
              title: "条件表达式", dataIndex: "conditionExpr", width: 320,
              render: (v: string) => <Tooltip title={v}><span className="mono">{v}</span></Tooltip>,
            },
            {
              title: "可被挑战解除", dataIndex: "challengeResolvable", width: 110,
              render: (v: boolean) => v ? <Tag color="orange">是</Tag> : <Tag>否</Tag>,
            },
            {
              title: "启用", dataIndex: "enabled", width: 80, fixed: "right",
              render: (v: boolean, r) => (
                <Tooltip title={canWrite ? "" : "当前角色无规则编辑权限"}>
                  <Switch size="small" checked={v} disabled={!canWrite} loading={toggle.isPending} onChange={(c) => toggle.mutate({ id: r.id, enabled: c })} />
                </Tooltip>
              ),
            },
            {
              title: "操作", width: 180, fixed: "right",
              render: (_, r) => (
                <Space size={4}>
                  <Button size="small" type="link" disabled={!canWrite} onClick={() => openEdit(r)}>编辑</Button>
                  <Button size="small" type="link" onClick={() => setRevisionsFor(r)}>历史</Button>
                  <Button
                    size="small" type="link" danger disabled={!canWrite}
                    onClick={() =>
                      Modal.confirm({
                        title: "退役规则",
                        content: (
                          <div>
                            <p>退役后该规则不再参与评分。已被历史决策引用的版本快照不会被破坏。</p>
                            <Input.TextArea id="retire-reason" placeholder="请填写退役原因（将写入审计）" rows={3} />
                          </div>
                        ),
                        onOk: () => {
                          const el = document.getElementById("retire-reason") as HTMLTextAreaElement | null;
                          const reason = el?.value?.trim();
                          if (!reason) { notify.warning("必须填写退役原因"); return Promise.reject(); }
                          return retire.mutateAsync({ id: r.id, reason });
                        },
                      })
                    }
                  >
                    退役
                  </Button>
                </Space>
              ),
            },
          ]}
        />
      )}

      <Modal
        open={edit.open}
        title={edit.rule?.id ? `编辑规则 ${edit.rule.code}` : "新建风控规则"}
        width={920}
        onCancel={() => setEdit({ open: false, rule: null, condition: { op: "AND", children: [] } })}
        onOk={submit}
        confirmLoading={save.isPending}
        okText="保存"
      >
        <Form form={form} layout="vertical">
          <Row gutter={12}>
            <Col span={8}>
              <Form.Item name="code" label="规则编码" rules={[{ required: !edit.rule?.id, message: "请输入规则编码" }]}>
                <Input disabled={!!edit.rule?.id} placeholder="例如 R-COUPON-DEVICE-CLUSTER" />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item name="name" label="规则名称" rules={[{ required: true, message: "请输入规则名称" }]}>
                <Input />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item name="scenario" label="适用场景">
                <Select options={SCENARIOS} />
              </Form.Item>
            </Col>
          </Row>
          <Row gutter={12}>
            <Col span={6}>
              <Form.Item name="score" label="风险分值（0-100）" rules={[{ required: true }]}>
                <InputNumber min={0} max={100} style={{ width: "100%" }} />
              </Form.Item>
            </Col>
            <Col span={6}>
              <Form.Item name="severity" label="严重级别">
                <Select options={SEVERITIES} />
              </Form.Item>
            </Col>
            <Col span={6}>
              <Form.Item name="priority" label="优先级（越小越先执行）">
                <InputNumber min={0} max={9999} style={{ width: "100%" }} />
              </Form.Item>
            </Col>
            <Col span={6}>
              <Form.Item name="enabled" label="启用" valuePropName="checked">
                <Switch />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item
            name="challengeResolvable" valuePropName="checked"
            label="该规则命中的风险可由一次成功的二次验证解除"
            tooltip="勾选后，用户完成 Challenge 验证时该规则的得分会被移除；未勾选的规则得分不会被挑战消除。"
          >
            <Switch />
          </Form.Item>
          <Form.Item name="description" label="规则说明">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>

        <Typography.Title level={5} style={{ marginTop: 4 }}>触发条件</Typography.Title>
        <ConditionBuilder
          value={edit.condition}
          onChange={(c) => setEdit((s) => ({ ...s, condition: c }))}
          fields={fields}
        />
      </Modal>

      <Modal
        open={!!revisionsFor} title={`规则变更历史 · ${revisionsFor?.code ?? ""}`}
        width={860} footer={null} onCancel={() => setRevisionsFor(null)}
      >
        {revisions.isLoading && <Skeleton active />}
        {revisions.error && <Alert type="error" showIcon message={apiErrorMessage(revisions.error)} />}
        {revisions.data && (
          <Table
            rowKey="id" size="small" dataSource={revisions.data.items} pagination={{ pageSize: 8 }}
            columns={[
              { title: "版本", dataIndex: "version", width: 70 },
              { title: "变更类型", dataIndex: "changeType", width: 100 },
              { title: "变更人", dataIndex: "changedBy", width: 140 },
              { title: "时间", dataIndex: "createdAt", width: 170, render: fmtTime },
              {
                title: "快照", dataIndex: "snapshot",
                render: (v: unknown) => (
                  <Collapse size="small" items={[{ key: "1", label: "查看快照 JSON", children: <pre className="mono">{JSON.stringify(v, null, 2)}</pre> }]} />
                ),
              },
            ]}
          />
        )}
      </Modal>
    </Card>
  );
}

/* ------------------------------------------------------------------ 策略版本 */
function VersionsTab({ canPublish, active, versions }: { canPublish: boolean; active: any; versions: any }) {
  const qc = useQueryClient();
  const [publishOpen, setPublishOpen] = useState(false);
  const [detailVersion, setDetailVersion] = useState<number | null>(null);

  const detail = useQuery({
    queryKey: ["strategy-version", detailVersion],
    enabled: detailVersion !== null,
    queryFn: async () => (await api.get(`/strategy/versions/${detailVersion}`)).data,
  });

  const publish = useMutation({
    mutationFn: async (body: Record<string, unknown>) => (await api.post("/strategy/publish", body)).data,
    onSuccess: (d) => {
      notify.success(`策略版本 v${d.version} 已发布，新请求立即使用新版本`);
      setPublishOpen(false);
      qc.invalidateQueries({ queryKey: ["strategy-versions"] });
      qc.invalidateQueries({ queryKey: ["strategy-active"] });
    },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  const rollback = useMutation({
    mutationFn: async ({ version, reason }: { version: number; reason: string }) =>
      (await api.post("/strategy/rollback", null, { params: { target_version: version, reason } })).data,
    onSuccess: (d) => {
      notify.success(`已回滚，生成新版本 v${d.version}（回滚自 v${d.rollbackOf}）`);
      qc.invalidateQueries({ queryKey: ["strategy-versions"] });
      qc.invalidateQueries({ queryKey: ["strategy-active"] });
    },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  const cfg = active?.active?.config ?? active?.defaultPolicy ?? {};

  return (
    <Card>
      {active?.active ? (
        <Alert
          type="success" showIcon style={{ marginBottom: 12 }}
          message={`当前生效策略版本：v${active.active.version} · ${active.active.name}（${active.active.ruleCount} 条规则）`}
          description={
            <div>
              <div style={{ marginBottom: 6 }}>
                评分阈值：<Tag color="green">0-{cfg?.thresholds?.lowMax ?? 59} 低风险 → Pass</Tag>
                <Tag color="orange">{((cfg?.thresholds?.lowMax ?? 59) + 1)}-{cfg?.thresholds?.mediumMax ?? 79} 中风险 → Challenge / Review</Tag>
                <Tag color="red">{((cfg?.thresholds?.mediumMax ?? 79) + 1)}-100 高风险 → Reject</Tag>
              </div>
              <Collapse
                size="small"
                items={[{
                  key: "cfg",
                  label: "查看完整策略配置（阈值 / 灰名单分值 / 融合方式 / 挑战配置）",
                  children: <pre className="mono">{JSON.stringify(cfg, null, 2)}</pre>,
                }]}
              />
            </div>
          }
        />
      ) : (
        <Alert type="warning" showIcon style={{ marginBottom: 12 }} message="当前没有生效的策略版本，规则不会参与评分" />
      )}

      <Space style={{ marginBottom: 12 }}>
        <Tooltip title={canPublish ? "" : "当前角色无发布权限（rule:publish）"}>
          <Button type="primary" disabled={!canPublish} onClick={() => setPublishOpen(true)}>发布新版本</Button>
        </Tooltip>
        <span style={{ color: "#8c8c8c", fontSize: 12 }}>
          发布 = 把当前启用的规则冻结为快照；历史决策持有原版本，后续编辑不会改写历史结论。
        </span>
      </Space>

      {versions?.items && (
        <Table
          rowKey="id" size="small" dataSource={versions.items} pagination={{ pageSize: 10 }}
          columns={[
            { title: "版本", dataIndex: "version", width: 70, render: (v: number) => <Tag color="blue">v{v}</Tag> },
            { title: "名称", dataIndex: "name", width: 200 },
            { title: "状态", dataIndex: "status", width: 90, render: (v: string) => v === "published" ? <Tag color="green">生效中</Tag> : <Tag>历史</Tag> },
            { title: "规则数", dataIndex: "ruleCount", width: 80 },
            { title: "配置指纹", dataIndex: "configHash", width: 160, render: (v: string) => <Tooltip title={v}><span className="mono">{v?.slice(0, 12)}…</span></Tooltip> },
            { title: "回滚自", dataIndex: "rollbackOf", width: 80, render: (v: number | null) => v ? `v${v}` : "-" },
            { title: "发布人", dataIndex: "publishedBy", width: 140 },
            { title: "发布时间", dataIndex: "publishedAt", width: 170, render: fmtTime },
            {
              title: "操作", width: 160,
              render: (_: unknown, r: { version: number; status: string }) => (
                <Space size={4}>
                  <Button size="small" type="link" onClick={() => setDetailVersion(r.version)}>详情</Button>
                  {r.status !== "published" && (
                    <Button
                      size="small" type="link" danger disabled={!canPublish}
                      onClick={() =>
                        Modal.confirm({
                          title: `回滚到策略版本 v${r.version}`,
                          content: (
                            <div>
                              <p>系统会以 v{r.version} 的规则快照与配置生成一个**新版本**并立即生效。</p>
                              <Input.TextArea id="rollback-reason" placeholder="请填写回滚原因（将写入审计）" rows={3} />
                            </div>
                          ),
                          onOk: () => {
                            const el = document.getElementById("rollback-reason") as HTMLTextAreaElement | null;
                            const reason = el?.value?.trim();
                            if (!reason) { notify.warning("必须填写回滚原因"); return Promise.reject(); }
                            return rollback.mutateAsync({ version: r.version, reason });
                          },
                        })
                      }
                    >
                      回滚到此版本
                    </Button>
                  )}
                </Space>
              ),
            },
          ]}
        />
      )}

      <PublishModal open={publishOpen} onCancel={() => setPublishOpen(false)} onSubmit={(v) => publish.mutate(v)} loading={publish.isPending} defaultConfig={cfg} />

      <Modal open={detailVersion !== null} title={`策略版本 v${detailVersion} 详情`} width={960} footer={null} onCancel={() => setDetailVersion(null)}>
        {detail.isLoading && <Skeleton active />}
        {detail.error && <Alert type="error" showIcon message={apiErrorMessage(detail.error)} />}
        {detail.data && (
          <div>
            <Descriptions size="small" column={2} bordered style={{ marginBottom: 12 }}>
              <Descriptions.Item label="版本">v{detail.data.version}</Descriptions.Item>
              <Descriptions.Item label="状态">{detail.data.status}</Descriptions.Item>
              <Descriptions.Item label="名称">{detail.data.name}</Descriptions.Item>
              <Descriptions.Item label="规则数">{detail.data.ruleCount}</Descriptions.Item>
              <Descriptions.Item label="发布人">{detail.data.publishedBy ?? "-"}</Descriptions.Item>
              <Descriptions.Item label="发布时间">{fmtTime(detail.data.publishedAt)}</Descriptions.Item>
            </Descriptions>
            <Alert type="info" showIcon style={{ marginBottom: 12 }} message="冻结的规则快照（发布时的完整副本）" />
            <Table
              rowKey="code" size="small" dataSource={detail.data.rules ?? []} pagination={{ pageSize: 8 }}
              columns={[
                { title: "编码", dataIndex: "code", width: 180, render: (v) => <span className="mono">{v}</span> },
                { title: "名称", dataIndex: "name", width: 180 },
                { title: "场景", dataIndex: "scenario", width: 100 },
                { title: "分值", dataIndex: "score", width: 60 },
                { title: "级别", dataIndex: "severity", width: 80, render: (v) => <SeverityTag value={v} /> },
                { title: "条件", dataIndex: "condition_expr", render: (v) => <span className="mono">{v}</span> },
              ]}
            />
            <Collapse size="small" style={{ marginTop: 12 }} items={[{ key: "cfg", label: "版本配置 JSON", children: <pre className="mono">{JSON.stringify(detail.data.config, null, 2)}</pre> }]} />
          </div>
        )}
      </Modal>
    </Card>
  );
}

function PublishModal({
  open, onCancel, onSubmit, loading, defaultConfig,
}: {
  open: boolean; onCancel: () => void; onSubmit: (v: Record<string, unknown>) => void;
  loading: boolean; defaultConfig: any;
}) {
  const [form] = Form.useForm();
  const th = Form.useWatch("thresholds", form);

  const initial = {
    name: `策略版本 v${new Date().toISOString().slice(0, 16)}`,
    description: "",
    thresholds: defaultConfig?.thresholds ?? { lowMax: 59, mediumMax: 79 },
    grayListScore: defaultConfig?.grayListScore ?? 12,
    fusion: defaultConfig?.fusion ?? "max",
    lateToleranceSeconds: defaultConfig?.lateToleranceSeconds ?? 300,
    challengeEnabled: defaultConfig?.challenge?.enabled ?? true,
    challengeScenarios: defaultConfig?.challenge?.scenarios ?? ["login", "coupon_receive", "order_create", "order_pay"],
    ttlSeconds: defaultConfig?.challenge?.ttlSeconds ?? 300,
    maxAttempts: defaultConfig?.challenge?.maxAttempts ?? 5,
    onFailure: defaultConfig?.challenge?.onFailure ?? "review",
  };

  const submit = async () => {
    const v = await form.validateFields();
    const { thresholds } = v;
    if (!(thresholds.lowMax >= 0 && thresholds.lowMax < thresholds.mediumMax && thresholds.mediumMax <= 100)) {
      notify.error("阈值必须满足 0 ≤ 低风险上限 < 中风险上限 ≤ 100");
      return;
    }
    Modal.confirm({
      title: "确认发布策略版本",
      content: "发布后新请求立即使用新版本；历史决策仍持有各自的旧版本快照，不受影响。",
      onOk: () =>
        onSubmit({
          name: v.name,
          description: v.description || "策略师发布",
          config: {
            thresholds: v.thresholds,
            grayListScore: v.grayListScore,
            fusion: v.fusion,
            lateToleranceSeconds: v.lateToleranceSeconds,
            challenge: {
              enabled: v.challengeEnabled,
              scenarios: v.challengeScenarios,
              ttlSeconds: v.ttlSeconds,
              maxAttempts: v.maxAttempts,
              onFailure: v.onFailure,
              onTimeout: v.onFailure,
            },
          },
        }),
    });
  };

  return (
    <Modal open={open} title="发布策略版本" width={760} onCancel={onCancel} onOk={submit} confirmLoading={loading} okText="发布">
      <Form form={form} layout="vertical" initialValues={initial}>
        <Row gutter={12}>
          <Col span={12}><Form.Item name="name" label="版本名称" rules={[{ required: true }]}><Input /></Form.Item></Col>
          <Col span={12}>
            <Form.Item name="fusion" label="规则分与模型分融合方式" tooltip="max：取两者较高值，保证模型低分不会抵消已命中的高风险规则">
              <Select options={[
                { value: "max", label: "max（规则分与模型分取高）" },
                { value: "rule_only", label: "rule_only（仅规则分）" },
                { value: "model_only", label: "model_only（仅模型分）" },
                { value: "weighted", label: "weighted（加权，实验性）" },
              ]} />
            </Form.Item>
          </Col>
        </Row>
        <Row gutter={12}>
          <Col span={6}><Form.Item name={["thresholds", "lowMax"]} label="低风险上限" rules={[{ required: true }]}><InputNumber min={0} max={99} style={{ width: "100%" }} /></Form.Item></Col>
          <Col span={6}><Form.Item name={["thresholds", "mediumMax"]} label="中风险上限" rules={[{ required: true }]}><InputNumber min={1} max={100} style={{ width: "100%" }} /></Form.Item></Col>
          <Col span={6}><Form.Item name="grayListScore" label="灰名单单条信号分"><InputNumber min={0} max={100} style={{ width: "100%" }} /></Form.Item></Col>
          <Col span={6}><Form.Item name="lateToleranceSeconds" label="迟到容忍（秒）"><InputNumber min={0} max={86400} style={{ width: "100%" }} /></Form.Item></Col>
        </Row>
        <Alert
          type="info" showIcon style={{ marginBottom: 12 }}
          message={th ? `当前阈值映射：0-${th.lowMax} Pass ｜ ${th.lowMax + 1}-${th.mediumMax} Challenge/Review ｜ ${th.mediumMax + 1}-100 Reject` : "请设置阈值"}
        />
        <Row gutter={12}>
          <Col span={6}><Form.Item name="challengeEnabled" label="启用二次验证" valuePropName="checked"><Switch /></Form.Item></Col>
          <Col span={6}><Form.Item name="ttlSeconds" label="挑战有效期（秒）"><InputNumber min={30} max={3600} style={{ width: "100%" }} /></Form.Item></Col>
          <Col span={6}><Form.Item name="maxAttempts" label="最大尝试次数"><InputNumber min={1} max={10} style={{ width: "100%" }} /></Form.Item></Col>
          <Col span={6}>
            <Form.Item name="onFailure" label="验证失败/超时去向">
              <Select options={[{ value: "review", label: "转人工审核 Review" }, { value: "reject", label: "直接拦截 Reject" }]} />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item name="challengeScenarios" label="允许二次验证的场景">
          <Select mode="multiple" options={Object.entries(EVENT_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
        </Form.Item>
        <Form.Item name="description" label="发布说明"><Input.TextArea rows={2} /></Form.Item>
      </Form>
    </Modal>
  );
}

/* ------------------------------------------------------------------ 名单库 */
function ListsTab({ canWrite }: { canWrite: boolean }) {
  const qc = useQueryClient();
  const [listType, setListType] = useState<string | undefined>();
  const [entityType, setEntityType] = useState<string | undefined>();
  const [keyword, setKeyword] = useState("");
  const [page, setPage] = useState(1);
  const [editing, setEditing] = useState<Record<string, unknown> | null>(null);
  const [importOpen, setImportOpen] = useState(false);

  const list = useQuery({
    queryKey: ["lists", listType, entityType, keyword, page],
    queryFn: async () =>
      (await api.get("/lists", { params: { listType, entityType, keyword: keyword || undefined, page, pageSize: 20 } })).data,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["lists"] });

  const save = useMutation({
    mutationFn: async (v: Record<string, unknown>) =>
      v.id ? (await api.put(`/lists/${v.id}`, v)).data : (await api.post("/lists", v)).data,
    onSuccess: () => { notify.success("名单条目已保存"); setEditing(null); invalidate(); },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  const remove = useMutation({
    mutationFn: async ({ id, reason }: { id: number; reason: string }) =>
      api.delete(`/lists/${id}`, { params: { reason } }),
    onSuccess: () => { notify.success("名单条目已移除"); invalidate(); },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  const downloadTemplate = async () => {
    const { data } = await api.get("/lists/import/template");
    const blob = new Blob([data.content], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = data.filename;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <Card>
      <Space wrap style={{ marginBottom: 12 }}>
        <Select allowClear placeholder="名单类型" style={{ width: 130 }} value={listType} onChange={setListType}
          options={Object.entries(LIST_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
        <Select allowClear placeholder="实体类型" style={{ width: 130 }} value={entityType} onChange={setEntityType}
          options={Object.entries(ENTITY_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
        <Input.Search placeholder="实体取值 / 原因" style={{ width: 220 }} allowClear onSearch={setKeyword} />
        <Button icon={<ReloadOutlined />} onClick={() => list.refetch()}>刷新</Button>
        <Tooltip title={canWrite ? "" : "当前角色无名单维护权限（list:write）"}>
          <Button type="primary" icon={<PlusOutlined />} disabled={!canWrite}
            onClick={() => setEditing({ listType: "black", entityType: "user", enabled: true })}>新增条目</Button>
        </Tooltip>
        <Tooltip title={canWrite ? "" : "当前角色无名单维护权限（list:write）"}>
          <Button icon={<UploadOutlined />} disabled={!canWrite} onClick={() => setImportOpen(true)}>批量导入</Button>
        </Tooltip>
        <Button icon={<DownloadOutlined />} onClick={downloadTemplate}>下载模板</Button>
      </Space>

      {list.data?.stats && (
        <Space style={{ marginBottom: 12 }}>
          {Object.entries(list.data.stats).map(([k, v]) => (
            <Tag key={k} color={k === "black" ? "red" : k === "white" ? "green" : "default"}>
              {LIST_TYPE_LABEL[k] || k}：{String(v)}
            </Tag>
          ))}
          <span style={{ color: "#8c8c8c", fontSize: 12 }}>共 {list.data.total} 条</span>
        </Space>
      )}
      <Alert
        type="info" showIcon style={{ marginBottom: 12 }}
        message="名单冲突裁决规则（确定性，不依赖数据库返回顺序）"
        description="黑名单 > 白名单 > 灰名单。黑名单命中直接拦截；仅白名单命中直接放行；灰名单不直接决定动作，按策略配置的「灰名单单条信号分」计入评分。"
      />

      {list.isLoading && <Skeleton active />}
      {list.error && <Alert type="error" showIcon message="名单加载失败" description={apiErrorMessage(list.error)} />}
      {list.data && list.data.items.length === 0 && <Alert type="warning" showIcon message="没有匹配的名单条目" />}
      {list.data && list.data.items.length > 0 && (
        <Table
          rowKey="id" size="small" dataSource={list.data.items}
          pagination={{ current: page, pageSize: 20, total: list.data.total, onChange: setPage }}
          columns={[
            { title: "名单", dataIndex: "listType", width: 90, render: (v: string) => <Tag color={v === "black" ? "red" : v === "white" ? "green" : "default"}>{LIST_TYPE_LABEL[v]}</Tag> },
            { title: "实体类型", dataIndex: "entityType", width: 100, render: (v: string) => ENTITY_TYPE_LABEL[v] || v },
            { title: "实体取值", dataIndex: "entityValue", width: 220, render: (v: string) => <span className="mono">{v}</span> },
            { title: "原因", dataIndex: "reason", width: 240, ellipsis: true },
            { title: "来源", dataIndex: "source", width: 110 },
            { title: "有效期至", dataIndex: "effectiveTo", width: 170, render: (v) => v ? fmtTime(v) : "长期有效" },
            { title: "启用", dataIndex: "enabled", width: 70, render: (v: boolean) => v ? <Tag color="green">启用</Tag> : <Tag>停用</Tag> },
            { title: "创建人", dataIndex: "createdBy", width: 130 },
            {
              title: "操作", width: 120,
              render: (_: unknown, r: Record<string, unknown>) => (
                <Space size={4}>
                  <Button size="small" type="link" disabled={!canWrite} onClick={() => setEditing(r)}>编辑</Button>
                  <Button size="small" type="link" danger disabled={!canWrite}
                    onClick={() => Modal.confirm({
                      title: "移除名单条目",
                      content: (
                        <div>
                          <p>将移除 <span className="mono">{String(r.entityType)}={String(r.entityValue)}</span>，操作会写入审计。</p>
                          <Input.TextArea id="list-remove-reason" placeholder="请填写移除原因" rows={3} />
                        </div>
                      ),
                      onOk: () => {
                        const el = document.getElementById("list-remove-reason") as HTMLTextAreaElement | null;
                        const reason = el?.value?.trim();
                        if (!reason) { notify.warning("必须填写移除原因"); return Promise.reject(); }
                        return remove.mutateAsync({ id: r.id as number, reason });
                      },
                    })}>移除</Button>
                </Space>
              ),
            },
          ]}
        />
      )}

      <Modal
        open={!!editing} title={editing?.id ? "编辑名单条目" : "新增名单条目"}
        onCancel={() => setEditing(null)} footer={null} destroyOnHidden
      >
        <Form
          layout="vertical"
          initialValues={editing ?? {}}
          onFinish={(v) => save.mutate({
            ...(editing?.id ? { id: editing.id } : {}),
            listType: v.listType, entityType: v.entityType, entityValue: v.entityValue,
            reason: v.reason, enabled: v.enabled,
            effectiveTo: v.effectiveTo ? new Date(v.effectiveTo).toISOString() : null,
          })}
        >
          <Form.Item name="listType" label="名单类型" rules={[{ required: true }]}>
            <Select options={Object.entries(LIST_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
          </Form.Item>
          <Form.Item name="entityType" label="实体类型" rules={[{ required: true }]}>
            <Select disabled={!!editing?.id} options={Object.entries(ENTITY_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
          </Form.Item>
          <Form.Item name="entityValue" label="实体取值" rules={[{ required: true, message: "请输入实体取值" }]}>
            <Input disabled={!!editing?.id} placeholder="用户编号 / 手机号 / IP / 设备号 / 收货地址" />
          </Form.Item>
          <Form.Item name="reason" label="加入原因"><Input.TextArea rows={2} /></Form.Item>
          <Form.Item name="effectiveTo" label="失效时间（留空表示长期有效）">
            <Input type="datetime-local" />
          </Form.Item>
          <Form.Item name="enabled" label="启用" valuePropName="checked"><Switch /></Form.Item>
          <Space>
            <Button type="primary" htmlType="submit" loading={save.isPending}>保存</Button>
            <Button onClick={() => setEditing(null)}>取消</Button>
          </Space>
        </Form>
      </Modal>

      <ImportModal open={importOpen} onClose={() => { setImportOpen(false); invalidate(); }} />
    </Card>
  );
}

function ImportModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [listType, setListType] = useState("black");
  const [entityType, setEntityType] = useState("user");
  const [content, setContent] = useState("");
  const [result, setResult] = useState<any>(null);

  const run = useMutation({
    mutationFn: async (dryRun: boolean) => {
      const fd = new FormData();
      fd.append("listType", listType);
      fd.append("entityType", entityType);
      fd.append("dryRun", String(dryRun));
      fd.append("content", content);
      return (await api.post("/lists/import", fd)).data;
    },
    onSuccess: (d) => {
      setResult(d);
      notify.success(d.dryRun ? "预检查完成，未写入数据库" : `导入完成：新增 ${d.inserted} 条`);
    },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  return (
    <Modal open={open} title="批量导入名单" width={880} onCancel={onClose} footer={null} destroyOnHidden>
      <Space style={{ marginBottom: 12 }} wrap>
        <Select style={{ width: 130 }} value={listType} onChange={setListType}
          options={Object.entries(LIST_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
        <Select style={{ width: 150 }} value={entityType} onChange={setEntityType}
          options={Object.entries(ENTITY_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
        <Upload
          accept=".csv,text/csv" showUploadList={false} beforeUpload={(file) => {
            const reader = new FileReader();
            reader.onload = () => setContent(String(reader.result || ""));
            reader.readAsText(file as unknown as Blob, "utf-8");
            return false;
          }}
        >
          <Button icon={<UploadOutlined />}>选择 CSV 文件</Button>
        </Upload>
        <Button onClick={() => run.mutate(true)} loading={run.isPending}>预检查（dryRun）</Button>
        <Button type="primary" onClick={() => run.mutate(false)} loading={run.isPending}
          disabled={!content.trim()}>正式导入</Button>
      </Space>
      <Input.TextArea
        rows={8} value={content} onChange={(e) => setContent(e.target.value)}
        placeholder="entityValue,reason,effectiveTo —— 每行一条，逗号分隔（可先点「下载模板」）"
        className="mono"
      />
      {result && (
        <div style={{ marginTop: 12 }}>
          <Space style={{ marginBottom: 8 }}>
            <Tag>总行数 {result.totalRows}</Tag>
            <Tag color="green">新增 {result.inserted}</Tag>
            <Tag color="orange">重复 {result.duplicates}</Tag>
            <Tag color="red">失败 {result.failed}</Tag>
            {result.dryRun && <Tag color="blue">预检查模式</Tag>}
          </Space>
          {result.errors?.length > 0 && (
            <>
              <Typography.Text strong>逐行错误反馈</Typography.Text>
              <Table rowKey="line" size="small" style={{ marginBottom: 8 }} pagination={{ pageSize: 6 }}
                dataSource={result.errors}
                columns={[{ title: "行号", dataIndex: "line", width: 70 }, { title: "错误", dataIndex: "msg" }]} />
            </>
          )}
          {result.preview?.length > 0 && (
            <>
              <Typography.Text strong>逐行处理结果</Typography.Text>
              <Table rowKey="line" size="small" pagination={{ pageSize: 8 }} dataSource={result.preview}
                columns={[
                  { title: "行号", dataIndex: "line", width: 70 },
                  { title: "实体取值", dataIndex: "entityValue", render: (v) => <span className="mono">{v}</span> },
                  { title: "结果", dataIndex: "result", width: 130, render: (v: string) => <Tag color={v === "duplicate" ? "orange" : "green"}>{v}</Tag> },
                ]} />
            </>
          )}
        </div>
      )}
    </Modal>
  );
}

/* ------------------------------------------------------------------ 特征字典 */
function DictionaryTab({ data, loading, error }: { data: any; loading: boolean; error: unknown }) {
  if (loading) return <Skeleton active />;
  if (error) return <Alert type="error" showIcon message="特征字典加载失败" description={apiErrorMessage(error)} />;
  if (!data) return null;
  return (
    <Card>
      {data.consistency && !data.consistency.ok && (
        <Alert
          type="error" showIcon style={{ marginBottom: 12 }}
          message="特征字典与实现存在漂移，请立即修复"
          description={<ul style={{ paddingLeft: 18 }}>{data.consistency.problems.map((p: string, i: number) => <li key={i}>{p}</li>)}</ul>}
        />
      )}
      <Alert
        type="info" showIcon style={{ marginBottom: 12 }}
        message={`特征字典版本 ${data.version}`}
        description={
          <div>
            <div>{data.description}</div>
            <div style={{ marginTop: 4 }}><b>去重规则：</b>{data.dedupRule}</div>
            <div><b>空值行为：</b>{data.nullBehavior}</div>
          </div>
        }
      />
      <Table
        rowKey="name" size="small" dataSource={data.features} pagination={{ pageSize: 20 }}
        columns={[
          { title: "特征名", dataIndex: "name", width: 260, render: (v) => <span className="mono">{v}</span> },
          { title: "中文名", dataIndex: "label", width: 200 },
          { title: "实体", dataIndex: "entity", width: 90 },
          { title: "窗口", dataIndex: "window", width: 80 },
          { title: "聚合", dataIndex: "aggregate", width: 90 },
          { title: "类型", dataIndex: "valueType", width: 80 },
          { title: "计算公式", dataIndex: "formula", width: 300 },
          { title: "数据来源", dataIndex: "source", width: 220 },
        ]}
      />
    </Card>
  );
}
