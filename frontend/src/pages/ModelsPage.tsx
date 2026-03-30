import { useState } from "react";
import {
  Alert, Button, Card, Col, Collapse, Descriptions, Empty, Form, Input, InputNumber, Modal, Row, Select, Skeleton, Space, Statistic, Table, Tag, Tooltip, Typography,
} from "antd";
import { CloudUploadOutlined, ExperimentOutlined, ReloadOutlined, RollbackOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import ReactECharts from "echarts-for-react";
import { api, apiErrorMessage } from "../api/client";
import { notify } from "../api/notify";
import { useSession } from "../store/session";
import { fmtPercent, fmtTime } from "../utils/format";

interface ModelRow {
  id: number; version: string; algorithm: string; status: string; featureVersion: string;
  datasetVersion: string; trainRows: number; testRows: number; metrics: any;
  artifactPath: string | null; trainedBy: string; trainedAt: string | null;
  publishedAt: string | null; publishedBy: string | null; notes: string | null;
  trainingConfig: any;
}

const ALGORITHMS = [
  { value: "hist_gradient_boosting", label: "HistGradientBoosting（默认，推荐）" },
  { value: "gradient_boosting", label: "GradientBoosting" },
  { value: "random_forest", label: "RandomForest" },
  { value: "logistic_regression", label: "LogisticRegression（线性，可解释性强）" },
];

export default function ModelsPage() {
  const qc = useQueryClient();
  const canRead = useSession((s) => s.can("model:read"));
  const canWrite = useSession((s) => s.can("model:write"));
  const canPublish = useSession((s) => s.can("model:publish"));
  const [trainOpen, setTrainOpen] = useState(false);
  const [reportVersion, setReportVersion] = useState<string | null>(null);
  const [form] = Form.useForm();

  const list = useQuery({
    queryKey: ["models"],
    enabled: canRead,
    queryFn: async () => (await api.get("/models")).data,
  });
  const report = useQuery({
    queryKey: ["model-report", reportVersion],
    enabled: !!reportVersion,
    queryFn: async () => (await api.get(`/models/${reportVersion}/report`)).data,
  });

  const train = useMutation({
    mutationFn: async (v: any) => (await api.post("/models/train", v)).data,
    onSuccess: (d) => {
      notify.success(`模型 ${d.version} 训练完成：测试集 F1=${d.metrics?.test?.f1}，PR-AUC=${d.metrics?.test?.prAuc}`);
      setTrainOpen(false);
      list.refetch();
    },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  const publish = useMutation({
    mutationFn: async ({ version, rollback }: { version: string; rollback?: boolean }) =>
      (await api.post(`/models/${version}/${rollback ? "rollback" : "publish"}`)).data,
    onSuccess: (d) => { notify.success(`模型 ${d.version} 已发布并对线上生效`); list.refetch(); },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  if (!canRead) return <Alert type="error" showIcon message="当前角色无模型查看权限（model:read）" />;

  const runtime = list.data?.runtime;

  return (
    <div>
      <h2 className="page-title">风险评分模型</h2>
      <div className="page-desc">
        真实训练、评估与发布风险评分模型。数据集按「用户实体分组 + 时间切分」，避免同团伙或未来数据泄漏进测试集。
        模型分与规则分按策略配置融合，模型不可用时会在决策证据中显式标注，不会用规则结果冒充模型输出。
      </div>

      {runtime && (
        <Alert
          type={runtime.loaded ? "success" : "warning"} showIcon style={{ marginBottom: 12 }}
          message={runtime.loaded ? `模型运行时已加载：${runtime.version}（${runtime.algorithm}）` : "当前没有加载任何模型，决策将退化为规则单引擎"}
          description={
            <div>
              <div>特征版本：{runtime.featureVersion ?? "-"}</div>
              {runtime.loadError && <div style={{ color: "#cf1322" }}>加载错误：{runtime.loadError}</div>}
            </div>
          }
        />
      )}

      <Card
        size="small" title="模型版本"
        extra={
          <Space>
            <Button size="small" icon={<ReloadOutlined />} onClick={() => list.refetch()}>刷新</Button>
            <Tooltip title={canWrite ? "" : "当前角色无模型训练权限（model:write）"}>
              <Button size="small" type="primary" icon={<ExperimentOutlined />} disabled={!canWrite} onClick={() => setTrainOpen(true)}>
                训练新模型
              </Button>
            </Tooltip>
          </Space>
        }
      >
        {list.isLoading && <Skeleton active />}
        {list.error && <Alert type="error" showIcon message="模型列表加载失败" description={apiErrorMessage(list.error)} />}
        {list.data && list.data.items.length === 0 && <Empty description="还没有训练过模型，请先点击「训练新模型」" />}
        {list.data && list.data.items.length > 0 && (
          <Table<ModelRow>
            rowKey="version" size="small" dataSource={list.data.items} pagination={{ pageSize: 10 }}
            scroll={{ x: 1500 }}
            columns={[
              {
                title: "版本", dataIndex: "version", width: 180, fixed: "left",
                render: (v: string, r) => (
                  <Space size={4}>
                    <span className="mono">{v}</span>
                    {r.status === "published" && <Tag color="green">当前生效</Tag>}
                  </Space>
                ),
              },
              { title: "算法", dataIndex: "algorithm", width: 180 },
              { title: "状态", dataIndex: "status", width: 90, render: (v: string) => v === "published" ? <Tag color="green">已发布</Tag> : <Tag>就绪</Tag> },
              { title: "特征版本", dataIndex: "featureVersion", width: 100 },
              { title: "数据集", dataIndex: "datasetVersion", width: 120 },
              { title: "训练/测试样本", width: 130, render: (_: unknown, r) => <span className="mono">{r.trainRows} / {r.testRows}</span> },
              { title: "Precision", width: 100, render: (_: unknown, r) => r.metrics?.test?.precision ?? "-" },
              { title: "Recall", width: 90, render: (_: unknown, r) => r.metrics?.test?.recall ?? "-" },
              { title: "F1", width: 90, render: (_: unknown, r) => r.metrics?.test?.f1 ?? "-" },
              { title: "PR-AUC", width: 90, render: (_: unknown, r) => r.metrics?.test?.prAuc ?? "-" },
              { title: "训练人", dataIndex: "trainedBy", width: 130 },
              { title: "训练时间", dataIndex: "trainedAt", width: 170, render: fmtTime },
              {
                title: "操作", width: 200, fixed: "right",
                render: (_: unknown, r) => (
                  <Space size={4}>
                    <Button size="small" type="link" onClick={() => setReportVersion(r.version)}>报告</Button>
                    {r.status !== "published" ? (
                      <Tooltip title={canPublish ? "" : "当前角色无模型发布权限（model:publish）"}>
                        <Button
                          size="small" type="link" icon={<CloudUploadOutlined />} disabled={!canPublish}
                          onClick={() => Modal.confirm({
                            title: `发布模型 ${r.version}`,
                            content: "发布后立即对线上实时请求生效；原生效模型会转为「就绪」状态。",
                            onOk: () => publish.mutateAsync({ version: r.version }),
                          })}
                        >发布</Button>
                      </Tooltip>
                    ) : (
                      <Tooltip title="回滚到该版本（重新加载该版本产物）">
                        <Button size="small" type="link" icon={<RollbackOutlined />} disabled={!canPublish}
                          onClick={() => publish.mutate({ version: r.version, rollback: true })}>回滚</Button>
                      </Tooltip>
                    )}
                  </Space>
                ),
              },
            ]}
          />
        )}
      </Card>

      <Card size="small" title="训练与评估口径" style={{ marginTop: 12 }}>
        <Row gutter={16}>
          <Col span={12}>
            <Typography.Paragraph style={{ fontSize: 13, marginBottom: 4 }}>
              <b>数据切分：</b>先按用户实体聚合，用户按最早事件时间排序后按比例切分为训练/测试集。
              这样保证同一实体不会同时出现在训练集和测试集（防同团伙泄漏），且测试集时间晚于训练集（防未来数据泄漏）。
            </Typography.Paragraph>
            <Typography.Paragraph style={{ fontSize: 13, marginBottom: 0 }}>
              <b>指标口径：</b>阈值固定 0.5，报告 Precision / Recall / F1 / PR-AUC / ROC-AUC / 混淆矩阵，并按场景分解。
              合成数据上的指标不代表生产环境效果。
            </Typography.Paragraph>
          </Col>
          <Col span={12}>
            <Alert
              type="warning" showIcon
              message="模型不参与名单直达判定"
              description="命中黑/白名单时直接给出结论，不会执行规则评分与模型推理（决策证据中的 executed 字段会如实标注）。模型分与规则分按策略配置的 fusion 方式融合，默认取两者较高值。"
            />
          </Col>
        </Row>
      </Card>

      <Modal
        open={trainOpen} title="训练风险评分模型" onCancel={() => setTrainOpen(false)} footer={null} destroyOnHidden
      >
        <Alert type="info" showIcon style={{ marginBottom: 12 }} message="训练为同步操作，通常需要数十秒，请勿关闭页面。" />
        <Form
          form={form} layout="vertical"
          initialValues={{ datasetVersion: "ds-demo-v1", algorithm: "hist_gradient_boosting", testSize: 0.3, randomState: 42 }}
          onFinish={(v) => train.mutate(v)}
        >
          <Form.Item name="datasetVersion" label="数据集版本" rules={[{ required: true }]}>
            <Input placeholder="ds-demo-v1" />
          </Form.Item>
          <Form.Item name="algorithm" label="算法"><Select options={ALGORITHMS} /></Form.Item>
          <Form.Item name="testSize" label="测试集比例" tooltip="同时决定实体分组比例">
            <InputNumber min={0.1} max={0.6} step={0.05} style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item name="randomState" label="随机种子"><InputNumber min={0} max={999999} style={{ width: "100%" }} /></Form.Item>
          <Button type="primary" htmlType="submit" loading={train.isPending} block>
            {train.isPending ? "正在训练（可能需要数十秒）…" : "开始训练"}
          </Button>
        </Form>
      </Modal>

      <Modal
        open={!!reportVersion} title={`模型评估报告 · ${reportVersion}`} width={1000}
        footer={null} onCancel={() => setReportVersion(null)}
      >
        {report.isLoading && <Skeleton active paragraph={{ rows: 8 }} />}
        {report.error && <Alert type="error" showIcon message="报告加载失败" description={apiErrorMessage(report.error)} />}
        {report.data && <ReportBody data={report.data} />}
      </Modal>
    </div>
  );
}

function ReportBody({ data }: { data: any }) {
  const t = data.test ?? {};
  const tr = data.train ?? {};
  const cm = t.confusionMatrix ?? {};
  const imp: [string, number][] = Object.entries(data.globalImportance ?? {})
    .slice(0, 15)
    .map(([k, v]) => [k, Number(v)] as [string, number]);

  return (
    <div>
      <Alert type="warning" showIcon style={{ marginBottom: 12 }} message="指标解读须知" description={data.disclaimer} />

      <Row gutter={12} style={{ marginBottom: 12 }}>
        <Col span={6}><Card size="small"><Statistic title="测试集 Precision" value={t.precision ?? 0} precision={4} /></Card></Col>
        <Col span={6}><Card size="small"><Statistic title="测试集 Recall" value={t.recall ?? 0} precision={4} /></Card></Col>
        <Col span={6}><Card size="small"><Statistic title="测试集 F1" value={t.f1 ?? 0} precision={4} /></Card></Col>
        <Col span={6}><Card size="small"><Statistic title="测试集 PR-AUC" value={t.prAuc ?? 0} precision={4} /></Card></Col>
      </Row>

      <Descriptions size="small" column={2} bordered style={{ marginBottom: 12 }}>
        <Descriptions.Item label="数据集版本">{data.datasetVersion}</Descriptions.Item>
        <Descriptions.Item label="切分方式" span={1}>{data.dataProfile ? `训练用户 ${data.dataProfile.trainUsers} / 测试用户 ${data.dataProfile.testUsers}` : "-"}</Descriptions.Item>
        <Descriptions.Item label="样本总量">{data.dataProfile?.rows ?? "-"}</Descriptions.Item>
        <Descriptions.Item label="正/负样本">{data.dataProfile ? `${data.dataProfile.positives} / ${data.dataProfile.negatives}` : "-"}</Descriptions.Item>
        <Descriptions.Item label="正样本占比">{fmtPercent(data.dataProfile?.positiveRate)}</Descriptions.Item>
        <Descriptions.Item label="训练集样本">{tr.sampleCount ?? "-"}</Descriptions.Item>
        <Descriptions.Item label="测试集样本">{t.sampleCount ?? "-"}</Descriptions.Item>
        <Descriptions.Item label="训练耗时">{data.durationSeconds != null ? `${data.durationSeconds} 秒` : "-"}</Descriptions.Item>
      </Descriptions>

      <Row gutter={12} style={{ marginBottom: 12 }}>
        <Col span={12}>
          <Card size="small" title="测试集混淆矩阵">
            <Table
              size="small" pagination={false} rowKey="k" dataSource={[
                { k: "预测为正", 实际为正: cm.tp, 实际为负: cm.fp },
                { k: "预测为负", 实际为正: cm.fn, 实际为负: cm.tn },
              ]}
              columns={[
                { title: "", dataIndex: "k", width: 100 },
                { title: "实际为正", dataIndex: "实际为正" },
                { title: "实际为负", dataIndex: "实际为负" },
              ]}
            />
          </Card>
        </Col>
        <Col span={12}>
          <Card size="small" title="测试集其它指标">
            <Descriptions size="small" column={1}>
              <Descriptions.Item label="ROC-AUC">{t.rocAuc ?? "不可计算"}</Descriptions.Item>
              <Descriptions.Item label="正样本数">{t.positives ?? "-"}</Descriptions.Item>
              <Descriptions.Item label="负样本数">{t.negatives ?? "-"}</Descriptions.Item>
              <Descriptions.Item label="判定阈值">{t.threshold ?? 0.5}</Descriptions.Item>
            </Descriptions>
          </Card>
        </Col>
      </Row>

      {imp.length > 0 && (
        <Card size="small" title="全局特征重要性（置换重要性，Top 15）" style={{ marginBottom: 12 }}>
          <ReactECharts
            style={{ height: 380 }}
            option={{
              grid: { left: 220, right: 30, top: 10, bottom: 30 },
              tooltip: { trigger: "axis" },
              xAxis: { type: "value", name: "重要性" },
              yAxis: { type: "category", data: imp.map(([k]) => k).reverse(), axisLabel: { fontSize: 11 } },
              series: [{ type: "bar", data: imp.map(([, v]) => Number(v.toFixed(6))).reverse(), itemStyle: { color: "#1668dc" } }],
            }}
          />
        </Card>
      )}

      {data.byScenario && Object.keys(data.byScenario).length > 0 && (
        <Card size="small" title="按场景分解的测试集指标">
          <Table
            rowKey="scenario" size="small" pagination={false}
            dataSource={Object.entries(data.byScenario).map(([scenario, v]: [string, any]) => ({
              scenario, sampleCount: v.sampleCount, positives: v.positives,
              precision: v.precision, recall: v.recall, f1: v.f1, prAuc: v.prAuc,
              positives_label: v.labelDistribution?.positive, negatives_label: v.labelDistribution?.negative,
            }))}
            columns={[
              { title: "场景", dataIndex: "scenario", width: 160 },
              { title: "样本数", dataIndex: "sampleCount", width: 80 },
              { title: "正/负", width: 90, render: (_: unknown, r: any) => `${r.positives_label ?? "-"} / ${r.negatives_label ?? "-"}` },
              { title: "Precision", dataIndex: "precision", width: 90 },
              { title: "Recall", dataIndex: "recall", width: 80 },
              { title: "F1", dataIndex: "f1", width: 80 },
              { title: "PR-AUC", dataIndex: "prAuc", width: 90 },
            ]}
          />
        </Card>
      )}

      <Collapse
        size="small" style={{ marginTop: 12 }}
        items={[
          { key: "train", label: "训练集指标", children: <pre className="mono">{JSON.stringify(tr, null, 2)}</pre> },
          { key: "raw", label: "完整指标 JSON", children: <pre className="mono" style={{ maxHeight: 300, overflow: "auto" }}>{JSON.stringify(data, null, 2)}</pre> },
        ]}
      />
    </div>
  );
}
