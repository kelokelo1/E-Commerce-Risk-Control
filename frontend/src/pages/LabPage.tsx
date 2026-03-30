import { useEffect, useMemo, useState } from "react";
import {
  Alert, Button, Card, Col, Collapse, DatePicker, Descriptions, Divider, Empty, Form, Input, InputNumber, Radio, Row, Select, Skeleton, Space, Spin, Switch, Table, Tabs, Tag, Tooltip, Typography,
} from "antd";
import { PlayCircleOutlined, ThunderboltOutlined, ReloadOutlined } from "@ant-design/icons";
import { useMutation, useQuery } from "@tanstack/react-query";
import dayjs from "dayjs";
import { api, apiErrorMessage } from "../api/client";
import { notify } from "../api/notify";
import { useSession } from "../store/session";
import { DecisionTag, RiskLevelTag, SeverityTag } from "../components/DecisionTag";
import FeatureSnapshotTable from "../components/FeatureSnapshotTable";
import TraceTimeline from "../components/TraceTimeline";
import { EVENT_TYPE_LABEL, type SimulateResult } from "../types";
import { fmtTime } from "../utils/format";

const REASON_CODES = [
  { value: "not_received", label: "未收到货" },
  { value: "damaged", label: "商品损坏" },
  { value: "wrong_item", label: "发错货" },
  { value: "quality", label: "质量问题" },
  { value: "no_longer_needed", label: "不想要了" },
  { value: "other", label: "其它" },
];

function genId(prefix: string) {
  return `${prefix}-${dayjs().format("YYYYMMDDHHmmss")}-${Math.floor(Math.random() * 1000)}`;
}

export default function LabPage() {
  const canRun = useSession((s) => s.can("simulate:run"));
  const [eventType, setEventType] = useState<string>("order_create");
  const [jsonMode, setJsonMode] = useState(false);
  const [jsonText, setJsonText] = useState("");
  const [result, setResult] = useState<SimulateResult | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [form] = Form.useForm();

  const templates = useQuery({
    queryKey: ["lab-templates"],
    queryFn: async () => (await api.get("/lab/templates")).data,
  });
  const versions = useQuery({
    queryKey: ["strategy-versions"],
    queryFn: async () => (await api.get("/strategy/versions")).data,
  });
  const history = useQuery({
    queryKey: ["lab-simulations"],
    queryFn: async () => (await api.get("/lab/simulations", { params: { limit: 20 } })).data,
  });

  const buildDefaults = (type: string) => ({
    eventId: genId("SIM"),
    eventType: type,
    userId: "U900001",
    businessActionId: genId("ACT"),
    eventTime: dayjs(),
    deviceId: "DEV-SIM-01",
    ip: "203.0.113.90",
    environment: "simulation",
    protocolVersion: "1.0",
    deviceEnv: { emulator: false, root: false, hook: false, vpn: false, os: "Android 13", model: "Pixel 7", appVersion: "3.2.1" },
    amountValue: "199.00",
    currency: "CNY",
  });

  useEffect(() => {
    form.setFieldsValue({ ...buildDefaults(eventType), orderId: genId("ORD"), couponId: genId("CPN"),
      paymentId: genId("PAY"), refundId: genId("RFD"), quantity: 1, receiverPhone: "13800001234",
      receiverAddress: "浙江省杭州市西湖区测试路 1 号" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [eventType]);

  const assemblePayload = (values: Record<string, any>) => {
    const base: Record<string, unknown> = {
      eventId: values.eventId,
      eventType: values.eventType,
      userId: values.userId,
      businessActionId: values.businessActionId || undefined,
      eventTime: values.eventTime ? dayjs(values.eventTime).toISOString() : dayjs().toISOString(),
      deviceId: values.deviceId || undefined,
      ip: values.ip || undefined,
      environment: values.environment || "simulation",
      protocolVersion: values.protocolVersion || "1.0",
      deviceEnv: values.deviceEnv || {},
    };
    const money = (v: string) => ({ value: String(v ?? "0.00"), currency: values.currency || "CNY" });
    switch (values.eventType) {
      case "login":
        base.loginResult = values.loginResult || "success";
        base.authMethod = values.authMethod || "password";
        if (values.failReason) base.failReason = values.failReason;
        break;
      case "coupon_receive":
        base.couponId = values.couponId;
        base.templateCode = values.templateCode || "CP-SUPER-1000";
        base.channel = values.channel || "app";
        base.faceValue = money(values.amountValue);
        break;
      case "order_create":
        base.orderId = values.orderId;
        base.sku = values.sku || "SKU-SNEAKER-003";
        base.quantity = Number(values.quantity ?? 1);
        base.amount = money(values.amountValue);
        base.receiverPhone = values.receiverPhone;
        base.receiverAddress = values.receiverAddress;
        break;
      case "order_pay":
        base.orderId = values.orderId;
        base.paymentId = values.paymentId;
        base.amount = money(values.amountValue);
        base.channel = values.channel || "wallet";
        break;
      case "after_sale_apply":
        base.refundId = values.refundId;
        base.orderId = values.orderId;
        base.refundAmount = money(values.amountValue);
        base.reasonCode = values.reasonCode || "not_received";
        base.receiverPhone = values.receiverPhone;
        base.receiverAddress = values.receiverAddress;
        break;
      default:
        break;
    }
    return base;
  };

  const simulate = useMutation({
    mutationFn: async (body: { event: Record<string, unknown>; scenarioName?: string; strategyVersion?: number }) =>
      (await api.post("/lab/simulate", body)).data as SimulateResult,
    onSuccess: (d) => {
      setResult(d);
      setErrorMsg(null);
      history.refetch();
      if (!d.valid) notify.warning("事件校验未通过，请查看链路中的失败步骤");
      else notify.success(`仿真完成：${d.decision?.decision}（${d.decision?.finalScore} 分）`);
    },
    onError: (e) => {
      setErrorMsg(apiErrorMessage(e));
      const detail = (e as { response?: { data?: { error?: { detail?: unknown } } } })?.response?.data?.error?.detail;
      if (Array.isArray(detail)) {
        setResult({ runNo: "-", valid: false, trace: { steps: [{ name: "事件校验", status: "failed", detail }] } });
      }
    },
  });

  const runForm = async () => {
    try {
      const v = await form.validateFields();
      simulate.mutate({ event: assemblePayload(v), scenarioName: v.scenarioName, strategyVersion: v.strategyVersion });
    } catch {
      /* 校验失败由 antd 展示 */
    }
  };

  const runJson = () => {
    try {
      const parsed = JSON.parse(jsonText);
      setJsonText(JSON.stringify(parsed, null, 2));
      simulate.mutate({ event: parsed });
    } catch (e) {
      notify.error(`JSON 解析失败：${(e as Error).message}`);
    }
  };

  const loadTemplate = (tpl: any) => {
    const ev = { ...tpl.event };
    if (!ev.eventTime) ev.eventTime = dayjs().toISOString();
    ev.eventId = genId("SIM");
    setJsonText(JSON.stringify(ev, null, 2));
    setEventType(ev.eventType);
    setJsonMode(true);
    notify.success(`已载入模板「${tpl.name}」，已切换到 JSON 模式，可直接执行`);
  };

  const ruleChain = useMemo(() => {
    const step = result?.trace?.steps?.find((s) => s.name === "规则判定链路");
    return (step?.detail as { chain?: any[] } | undefined)?.chain ?? [];
  }, [result]);
  const [onlyHits, setOnlyHits] = useState(false);
  const [onlyHitsInput, setOnlyHitsInput] = useState("");
  const shownChain = useMemo(
    () =>
      ruleChain
        .filter((r) => (onlyHits ? r.matched : true))
        .filter((r) => !onlyHitsInput || JSON.stringify(r).toLowerCase().includes(onlyHitsInput.toLowerCase())),
    [ruleChain, onlyHits, onlyHitsInput]
  );

  return (
    <div>
      <h2 className="page-title">事件仿真测试</h2>
      <div className="page-desc">
        构造单条事件并触发真实引擎检测，逐步回溯「事件校验 → 名单匹配 → 特征计算 → 规则判定 → 模型推理 → 决策仲裁」全过程。
        仿真运行在隔离命名空间：不写业务表、不建案、不发券、不影响在线统计与特征缓存。
      </div>

      <Row gutter={12}>
        <Col span={9}>
          <Card title="1. 载入用例模板" size="small" style={{ marginBottom: 12 }}>
            {templates.isLoading && <Skeleton active paragraph={{ rows: 3 }} />}
            {templates.error && <Alert type="error" showIcon message={apiErrorMessage(templates.error)} />}
            {templates.data && (
              <Space direction="vertical" size={6} style={{ width: "100%" }}>
                {templates.data.items.map((t: any) => (
                  <div key={t.name} style={{ border: "1px solid #f0f0f0", borderRadius: 6, padding: 8 }}>
                    <Space style={{ justifyContent: "space-between", width: "100%" }}>
                      <div>
                        <div style={{ fontWeight: 600, fontSize: 13 }}>{t.name}</div>
                        <div style={{ color: "#8c8c8c", fontSize: 12 }}>{t.expectation}</div>
                      </div>
                      <Button size="small" icon={<ThunderboltOutlined />} onClick={() => loadTemplate(t)}>载入</Button>
                    </Space>
                  </div>
                ))}
              </Space>
            )}
          </Card>

          <Card title="2. 事件参数" size="small">
            <Radio.Group
              value={jsonMode ? "json" : "form"} onChange={(e) => setJsonMode(e.target.value === "json")}
              optionType="button" buttonStyle="solid" size="small" style={{ marginBottom: 12 }}
              options={[{ value: "form", label: "表单模式" }, { value: "json", label: "JSON 模式" }]}
            />
            {!jsonMode ? (
              <Form form={form} layout="vertical" size="small" initialValues={buildDefaults(eventType)}>
                <Form.Item name="eventType" label="事件类型">
                  <Select onChange={setEventType} options={Object.entries(EVENT_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
                </Form.Item>
                <Row gutter={8}>
                  <Col span={12}><Form.Item name="eventId" label="事件编号" rules={[{ required: true }]}><Input /></Form.Item></Col>
                  <Col span={12}><Form.Item name="userId" label="用户编号" rules={[{ required: true }]}><Input /></Form.Item></Col>
                </Row>
                <Row gutter={8}>
                  <Col span={12}><Form.Item name="eventTime" label="事件时间" rules={[{ required: true }]}><DatePicker showTime style={{ width: "100%" }} /></Form.Item></Col>
                  <Col span={12}><Form.Item name="businessActionId" label="业务动作编号"><Input /></Form.Item></Col>
                </Row>
                <Row gutter={8}>
                  <Col span={12}><Form.Item name="deviceId" label="设备编号"><Input /></Form.Item></Col>
                  <Col span={12}><Form.Item name="ip" label="IP 地址"><Input /></Form.Item></Col>
                </Row>

                <Divider plain style={{ margin: "8px 0", fontSize: 12 }}>设备环境指纹</Divider>
                <Row gutter={8}>
                  <Col span={6}><Form.Item name={["deviceEnv", "emulator"]} label="模拟器" valuePropName="checked"><Switch size="small" /></Form.Item></Col>
                  <Col span={6}><Form.Item name={["deviceEnv", "root"]} label="越狱" valuePropName="checked"><Switch size="small" /></Form.Item></Col>
                  <Col span={6}><Form.Item name={["deviceEnv", "hook"]} label="注入" valuePropName="checked"><Switch size="small" /></Form.Item></Col>
                  <Col span={6}><Form.Item name={["deviceEnv", "vpn"]} label="代理" valuePropName="checked"><Switch size="small" /></Form.Item></Col>
                </Row>

                <Divider plain style={{ margin: "8px 0", fontSize: 12 }}>业务专属字段</Divider>
                {eventType === "login" && (
                  <Row gutter={8}>
                    <Col span={12}><Form.Item name="loginResult" label="登录结果"><Select options={[{ value: "success", label: "成功" }, { value: "fail", label: "失败" }]} /></Form.Item></Col>
                    <Col span={12}><Form.Item name="authMethod" label="认证方式"><Select options={[{"value":"password","label":"密码"},{"value":"sms","label":"短信"},{"value":"wechat","label":"微信"},{"value":"face","label":"人脸"}].map(o=>({value:o.value,label:o.label}))} /></Form.Item></Col>
                  </Row>
                )}
                {eventType === "coupon_receive" && (
                  <Row gutter={8}>
                    <Col span={12}><Form.Item name="couponId" label="优惠券编号"><Input /></Form.Item></Col>
                    <Col span={12}><Form.Item name="templateCode" label="券模板编码"><Input /></Form.Item></Col>
                  </Row>
                )}
                {(eventType === "order_create" || eventType === "order_pay" || eventType === "after_sale_apply") && (
                  <Form.Item name="orderId" label="订单编号"><Input /></Form.Item>
                )}
                {eventType === "order_pay" && (
                  <Form.Item name="paymentId" label="支付流水号"><Input /></Form.Item>
                )}
                {eventType === "after_sale_apply" && (
                  <Row gutter={8}>
                    <Col span={12}><Form.Item name="refundId" label="退款单编号"><Input /></Form.Item></Col>
                    <Col span={12}><Form.Item name="reasonCode" label="退款原因"><Select options={REASON_CODES} /></Form.Item></Col>
                  </Row>
                )}
                {eventType === "order_create" && (
                  <Row gutter={8}>
                    <Col span={8}><Form.Item name="sku" label="商品 SKU"><Input /></Form.Item></Col>
                    <Col span={8}><Form.Item name="quantity" label="数量"><InputNumber min={1} max={999} style={{ width: "100%" }} /></Form.Item></Col>
                    <Col span={8}><Form.Item name="amountValue" label="金额(元)"><Input /></Form.Item></Col>
                  </Row>
                )}
                {eventType !== "login" && eventType !== "order_create" && (
                  <Row gutter={8}>
                    <Col span={12}><Form.Item name="amountValue" label="金额(元)"><Input /></Form.Item></Col>
                    <Col span={12}><Form.Item name="currency" label="币种"><Input /></Form.Item></Col>
                  </Row>
                )}
                {(eventType === "order_create" || eventType === "after_sale_apply") && (
                  <Row gutter={8}>
                    <Col span={12}><Form.Item name="receiverPhone" label="收货手机号"><Input /></Form.Item></Col>
                    <Col span={12}><Form.Item name="receiverAddress" label="收货地址"><Input /></Form.Item></Col>
                  </Row>
                )}
                <Row gutter={8}>
                  <Col span={12}>
                    <Form.Item name="strategyVersion" label="指定策略版本（留空=当前生效）">
                      <Select allowClear options={(versions.data?.items ?? []).map((v: any) => ({ value: v.version, label: `v${v.version} ${v.name}` }))} />
                    </Form.Item>
                  </Col>
                  <Col span={12}><Form.Item name="scenarioName" label="标注场景（可选）"><Input placeholder="例如 coupon_farming" /></Form.Item></Col>
                </Row>
              </Form>
            ) : (
              <Input.TextArea
                rows={22} value={jsonText} onChange={(e) => setJsonText(e.target.value)} className="mono"
                placeholder='{"eventId":"SIM-1","eventType":"order_create",...}'
              />
            )}

            <Space style={{ marginTop: 12 }}>
              {!jsonMode ? (
                <Button type="primary" icon={<PlayCircleOutlined />} loading={simulate.isPending} disabled={!canRun} onClick={runForm}>
                  执行仿真
                </Button>
              ) : (
                <>
                  <Button type="primary" icon={<PlayCircleOutlined />} loading={simulate.isPending} disabled={!canRun} onClick={runJson}>
                    执行仿真
                  </Button>
                  <Button onClick={() => { try { setJsonText(JSON.stringify(JSON.parse(jsonText), null, 2)); notify.success("已格式化"); } catch { notify.error("JSON 格式错误"); } }}>
                    格式化
                  </Button>
                </>
              )}
              {!canRun && <span style={{ color: "#8c8c8c", fontSize: 12 }}>当前角色无仿真权限（simulate:run）</span>}
            </Space>
          </Card>
        </Col>

        <Col span={15}>
          <Card
            title="3. 判定链路回溯" size="small"
            extra={result?.runNo ? <span className="mono" style={{ fontSize: 12 }}>运行编号 {result.runNo}</span> : null}
          >
            {simulate.isPending && (
              <div style={{ textAlign: "center", padding: 60 }}>
                <Spin size="large" tip="正在运行真实引擎（名单 → 特征 → 规则 → 模型 → 仲裁）…"><div style={{ padding: 24 }} /></Spin>
              </div>
            )}
            {!simulate.isPending && errorMsg && <Alert type="error" showIcon message="仿真执行失败" description={errorMsg} style={{ marginBottom: 12 }} />}
            {!simulate.isPending && !result && (
              <Empty description="左侧配置事件参数后点击「执行仿真」，这里会展示完整判定链路" />
            )}
            {!simulate.isPending && result && (
              <div>
                {result.valid && result.decision && (
                  <Card size="small" style={{ marginBottom: 12, background: "#fafafa" }}>
                    <Space size={24} wrap>
                      <div>
                        <div style={{ color: "#8c8c8c", fontSize: 12 }}>最终结论</div>
                        <div style={{ fontSize: 22 }}><DecisionTag value={result.decision.decision} /></div>
                      </div>
                      <div>
                        <div style={{ color: "#8c8c8c", fontSize: 12 }}>风险等级</div>
                        <div style={{ fontSize: 18 }}><RiskLevelTag value={result.decision.riskLevel} /></div>
                      </div>
                      <div>
                        <div style={{ color: "#8c8c8c", fontSize: 12 }}>综合分</div>
                        <div style={{ fontSize: 22, fontWeight: 600 }}>{result.decision.finalScore}</div>
                      </div>
                      <div>
                        <div style={{ color: "#8c8c8c", fontSize: 12 }}>规则分 / 模型分 / 灰名单分</div>
                        <div className="mono">
                          {result.decision.ruleScore} / {result.decision.modelScore ?? "模型不可用"} / {result.decision.grayListScore}
                        </div>
                      </div>
                      <div>
                        <div style={{ color: "#8c8c8c", fontSize: 12 }}>评分来源 / 耗时</div>
                        <div className="mono">{result.decision.scoreSource} · {result.decision.latencyMs} ms</div>
                      </div>
                    </Space>
                    <Divider style={{ margin: "10px 0" }} />
                    <Space direction="vertical" size={2} style={{ width: "100%" }}>
                      {(result.decision.reasons || []).map((r: { source: string; code: string; text: string; weight?: number | null }, i: number) => (
                        <div key={i} style={{ fontSize: 12 }}>
                          <Tag color={r.source === "list" ? "red" : r.source === "model" ? "purple" : r.source === "system" ? "default" : "blue"}>
                            {r.source}
                          </Tag>
                          <span className="mono">{r.code}</span> {r.text}
                          {r.weight !== null && r.weight !== undefined && <span style={{ color: "#8c8c8c" }}>（{r.weight} 分）</span>}
                        </div>
                      ))}
                    </Space>
                  </Card>
                )}

                {result.notes && (
                  <Alert type="info" showIcon style={{ marginBottom: 12 }} message="仿真隔离说明"
                    description={<ul style={{ paddingLeft: 18, margin: 0 }}>{result.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>} />
                )}

                <Tabs
                  size="small"
                  items={[
                    {
                      key: "chain", label: "执行链路",
                      children: <TraceTimeline steps={result.trace?.steps ?? []} />,
                    },
                    {
                      key: "rules", label: `规则判定链路（${ruleChain.filter((r) => r.matched).length}/${ruleChain.length} 命中）`,
                      children: (
                        <div>
                          <Space style={{ marginBottom: 8 }}>
                            <Switch size="small" checked={onlyHits} onChange={setOnlyHits} /> <span style={{ fontSize: 12 }}>只看命中</span>
                            <Input.Search size="small" placeholder="过滤规则" style={{ width: 200 }} onChange={(e) => setOnlyHitsInput(e.target.value)} />
                          </Space>
                          {ruleChain.length === 0 ? <Empty description="没有规则被求值" /> : (
                            <Table
                              rowKey="code" size="small" dataSource={shownChain} pagination={{ pageSize: 10 }}
                              columns={[
                                { title: "规则编码", dataIndex: "code", width: 190, render: (v: string) => <span className="mono">{v}</span> },
                                { title: "名称", dataIndex: "name", width: 180 },
                                { title: "分值", dataIndex: "score", width: 60 },
                                { title: "级别", dataIndex: "severity", width: 80, render: (v: string) => <SeverityTag value={v} /> },
                                {
                                  title: "命中", dataIndex: "matched", width: 70,
                                  render: (v: boolean) => v ? <Tag color="green">命中</Tag> : <Tag>未命中</Tag>,
                                },
                                { title: "条件表达式", dataIndex: "conditionExpr", width: 260, render: (v: string) => <Tooltip title={v}><span className="mono">{v}</span></Tooltip> },
                                {
                                  title: "实际取值", dataIndex: "actualValues",
                                  render: (v: Record<string, unknown>) => (
                                    <Space size={4} wrap>
                                      {Object.entries(v || {}).map(([k, val]) => (
                                        <Tag key={k} className="mono">{k}={val === null || val === undefined ? "null" : String(val)}</Tag>
                                      ))}
                                    </Space>
                                  ),
                                },
                              ]}
                            />
                          )}
                        </div>
                      ),
                    },
                    {
                      key: "features", label: "特征快照",
                      children: (
                        <div>
                          {result.featureSnapshot && (
                            <Alert
                              type={result.featureSnapshot.source === "sql" ? "warning" : "info"} showIcon style={{ marginBottom: 8 }}
                              message={`特征版本 ${result.featureSnapshot.featureVersion} · 计算方式 ${result.featureSnapshot.source === "sql" ? "重新计算（隔离，不读写在线缓存）" : "在线缓存"} · 耗时 ${result.featureSnapshot.latencyMs} ms`}
                            />
                          )}
                          <FeatureSnapshotTable snapshot={result.featureSnapshot} />
                        </div>
                      ),
                    },
                    {
                      key: "lists", label: "名单证据",
                      children: (
                        <div>
                          {result.listEvidence && (result.listEvidence.blackHit || result.listEvidence.whiteHit) && (
                            <Alert type="warning" showIcon style={{ marginBottom: 8 }}
                              message="名单直达：规则与模型不参与最终判定（scoreSource 会标注为 blacklist / whitelist）" />
                          )}
                          {result.listEvidence?.hits?.length ? (
                            <Table
                              rowKey={(r: any) => `${r.entityType}:${r.entityValue}:${r.listType}`}
                              size="small" dataSource={result.listEvidence.hits} pagination={false}
                              columns={[
                                { title: "名单", dataIndex: "listType", width: 90 },
                                { title: "实体", dataIndex: "entityType", width: 90 },
                                { title: "取值", dataIndex: "entityValue", render: (v: string) => <span className="mono">{v}</span> },
                                { title: "原因", dataIndex: "reason" },
                              ]}
                            />
                          ) : <Empty description="未命中任何名单" />}
                        </div>
                      ),
                    },
                    {
                      key: "model", label: "模型证据",
                      children: result.modelEvidence ? (
                        <div>
                          <Descriptions size="small" column={2} bordered style={{ marginBottom: 8 }}>
                            <Descriptions.Item label="状态">{result.modelEvidence.status}</Descriptions.Item>
                            <Descriptions.Item label="模型版本">{result.modelEvidence.version ?? "-"}</Descriptions.Item>
                            <Descriptions.Item label="风险分">{result.modelEvidence.score ?? "不可用"}</Descriptions.Item>
                            <Descriptions.Item label="耗时">{result.modelEvidence.durationMs} ms</Descriptions.Item>
                          </Descriptions>
                          {result.modelEvidence.status !== "ok" && (
                            <Alert type="warning" showIcon style={{ marginBottom: 8 }}
                              message="风险模型不可用，本次综合分仅由规则与名单得出"
                              description={result.modelEvidence.error} />
                          )}
                          {result.modelEvidence.explanation?.length > 0 && (
                            <Table
                              rowKey="feature" size="small" pagination={false}
                              dataSource={result.modelEvidence.explanation}
                              columns={[
                                { title: "特征", dataIndex: "feature", render: (v: string) => <span className="mono">{v}</span> },
                                { title: "实际值", dataIndex: "value" },
                                { title: "基线值", dataIndex: "baseline" },
                                { title: "贡献度", dataIndex: "contribution" },
                                { title: "全局重要性", dataIndex: "globalImportance" },
                              ]}
                            />
                          )}
                        </div>
                      ) : <Empty />,
                    },
                  ]}
                />
              </div>
            )}
          </Card>

          <Card title="仿真历史" size="small" style={{ marginTop: 12 }}
            extra={<Button size="small" icon={<ReloadOutlined />} onClick={() => history.refetch()}>刷新</Button>}>
            {history.data?.items?.length ? (
              <Table
                rowKey="runNo" size="small" dataSource={history.data.items} pagination={{ pageSize: 6 }}
                columns={[
                  { title: "运行编号", dataIndex: "runNo", width: 190, render: (v: string) => <span className="mono">{v}</span> },
                  { title: "事件类型", dataIndex: "eventType", width: 110, render: (v: string) => EVENT_TYPE_LABEL[v] || v },
                  { title: "场景标注", dataIndex: "scenarioName", width: 140, render: (v) => v || "-" },
                  { title: "策略版本", dataIndex: "strategyVersion", width: 90, render: (v) => v ? `v${v}` : "-" },
                  { title: "模型版本", dataIndex: "modelVersion", width: 150, render: (v) => v || "未发布" },
                  { title: "执行人", dataIndex: "createdBy", width: 130 },
                  { title: "时间", dataIndex: "createdAt", width: 170, render: fmtTime },
                  {
                    title: "操作", width: 90,
                    render: (_: unknown, r: any) => (
                      <Button size="small" type="link" onClick={() => {
                        setJsonText(JSON.stringify(r.inputPayload, null, 2));
                        setJsonMode(true);
                        setEventType(r.eventType);
                        notify.success("已回填该次仿真的输入，可修改后重放");
                      }}>回填重放</Button>
                    ),
                  },
                ]}
              />
            ) : <Empty description="还没有仿真记录" />}
          </Card>
        </Col>
      </Row>
    </div>
  );
}
