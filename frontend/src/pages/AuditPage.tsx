import { useState } from "react";
import {
  Alert, Badge, Button, Card, Col, Collapse, Descriptions, Empty, Input, Modal, Result, Row, Select, Skeleton, Space, Statistic, Table, Tag, Tooltip, Typography,
} from "antd";
import { CheckCircleOutlined, ReloadOutlined, SafetyOutlined, SyncOutlined } from "@ant-design/icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, apiErrorMessage } from "../api/client";
import { notify } from "../api/notify";
import { useSession } from "../store/session";
import { fmtTime } from "../utils/format";

interface AuditRow {
  seq: number; actorName: string; actorRole: string; action: string; objectType: string;
  objectId: string | null; before: unknown; after: unknown; reason: string | null;
  traceId: string | null; result: string; prevHash: string; hash: string; createdAt: string;
}

export default function AuditPage() {
  const canRead = useSession((s) => s.can("audit:read"));
  const canAdmin = useSession((s) => s.can("admin:config"));

  if (!canRead) {
    return (
      <Result
        status="403" title="无审计查看权限"
        subTitle="审计日志涉及全量操作留痕与合规要求，仅对系统管理员（audit:read）开放。当前角色无法查看，也无法通过接口绕过。"
      />
    );
  }
  return <AuditInner canAdmin={canAdmin} />;
}

function AuditInner({ canAdmin }: { canAdmin: boolean }) {
  const qc = useQueryClient();
  const [action, setAction] = useState<string | undefined>();
  const [actor, setActor] = useState("");
  const [page, setPage] = useState(1);

  const actions = useQuery({
    queryKey: ["audit-actions"],
    queryFn: async () => (await api.get("/audit/actions")).data,
  });
  const logs = useQuery({
    queryKey: ["audit", action, actor, page],
    queryFn: async () => (await api.get("/audit", { params: { action, actor: actor || undefined, page, pageSize: 30 } })).data,
  });
  const system = useQuery({
    queryKey: ["audit-system"],
    queryFn: async () => (await api.get("/audit/system")).data,
  });
  const outbox = useQuery({
    queryKey: ["admin-outbox"],
    enabled: canAdmin,
    queryFn: async () => (await api.get("/admin/outbox")).data,
  });

  const [chain, setChain] = useState<any>(null);
  const verify = useMutation({
    mutationFn: async () => (await api.get("/audit/verify")).data,
    onSuccess: setChain,
    onError: (e) => notify.error(apiErrorMessage(e)),
  });
  const retryOutbox = useMutation({
    mutationFn: async () => (await api.post("/admin/outbox/retry")).data,
    onSuccess: (d) => { notify.success(`已重新入队 ${d.requeued} 条失败消息`); outbox.refetch(); },
    onError: (e) => notify.error(apiErrorMessage(e)),
  });
  const rebuild = useMutation({
    mutationFn: async () => (await api.post("/admin/rebuild-features")).data,
    onSuccess: (d) => notify.success(`已按持久化事件重建滑动窗口：重放 ${d.replayedEvents} 条事件，清理 ${d.clearedKeys} 个缓存键`),
    onError: (e) => notify.error(apiErrorMessage(e)),
  });

  return (
    <div>
      <h2 className="page-title">审计与系统运行</h2>
      <div className="page-desc">
        全量记录策略/模型发布、名单变更、案件操作、二次验证与业务处置。审计表对运行时角色只开放插入与查询，
        并通过哈希链提供篡改检测能力。
      </div>

      <Row gutter={12}>
        <Col span={16}>
          <Card
            size="small" title="审计日志"
            extra={
              <Space>
                <Select
                  allowClear size="small" placeholder="动作类型" style={{ width: 180 }}
                  value={action} onChange={(v) => { setAction(v); setPage(1); }}
                  options={(actions.data?.items ?? []).map((a: any) => ({ value: a.action, label: `${a.action}（${a.count}）` }))}
                />
                <Input.Search size="small" placeholder="操作者" style={{ width: 160 }} allowClear onSearch={(v) => { setActor(v); setPage(1); }} />
                <Button size="small" icon={<ReloadOutlined />} onClick={() => logs.refetch()}>刷新</Button>
              </Space>
            }
          >
            {logs.isLoading && <Skeleton active />}
            {logs.error && <Alert type="error" showIcon message="审计日志加载失败" description={apiErrorMessage(logs.error)} />}
            {logs.data && logs.data.items.length === 0 && <Empty description="没有符合条件的审计记录" />}
            {logs.data && logs.data.items.length > 0 && (
              <Table<AuditRow>
                rowKey="seq" size="small" dataSource={logs.data.items}
                pagination={{ current: page, pageSize: 30, total: logs.data.total, onChange: setPage }}
                expandable={{
                  expandedRowRender: (r) => (
                    <Row gutter={12}>
                      <Col span={12}>
                        <Typography.Text strong>变更前</Typography.Text>
                        <pre className="mono" style={{ maxHeight: 220, overflow: "auto", background: "#fff1f0", padding: 8, borderRadius: 4 }}>
                          {r.before ? JSON.stringify(r.before, null, 2) : "（无）"}
                        </pre>
                      </Col>
                      <Col span={12}>
                        <Typography.Text strong>变更后</Typography.Text>
                        <pre className="mono" style={{ maxHeight: 220, overflow: "auto", background: "#f6ffed", padding: 8, borderRadius: 4 }}>
                          {r.after ? JSON.stringify(r.after, null, 2) : "（无）"}
                        </pre>
                      </Col>
                      <Col span={24} style={{ marginTop: 8 }}>
                        <Space direction="vertical" size={2}>
                          <span style={{ fontSize: 12 }}>追踪 ID：<span className="mono">{r.traceId ?? "-"}</span></span>
                          <span style={{ fontSize: 12 }}>前序哈希：<span className="mono">{r.prevHash}</span></span>
                          <span style={{ fontSize: 12 }}>本条哈希：<span className="mono">{r.hash}</span></span>
                        </Space>
                      </Col>
                    </Row>
                  ),
                }}
                scroll={{ x: 1300 }}
                columns={[
                  { title: "序号", dataIndex: "seq", width: 90, render: (v: number) => <span className="mono">{v}</span> },
                  { title: "时间", dataIndex: "createdAt", width: 170, render: fmtTime },
                  { title: "操作者", dataIndex: "actorName", width: 140 },
                  { title: "角色", dataIndex: "actorRole", width: 110, render: (v: string) => <Tag>{v}</Tag> },
                  { title: "动作", dataIndex: "action", width: 170, render: (v: string) => <Tag color="blue">{v}</Tag> },
                  { title: "对象类型", dataIndex: "objectType", width: 140 },
                  { title: "对象 ID", dataIndex: "objectId", width: 160, render: (v) => v ? <span className="mono">{v}</span> : "-" },
                  {
                    title: "结果", dataIndex: "result", width: 110,
                    render: (v: string) => v === "success" ? <Badge status="success" text="成功" /> :
                      v === "partial_failure" ? <Badge status="warning" text="部分失败" /> :
                      <Badge status="error" text={v} />,
                  },
                  { title: "原因", dataIndex: "reason", width: 220, ellipsis: true },
                  { title: "哈希", dataIndex: "hash", width: 130, render: (v: string) => <Tooltip title={v}><span className="mono">{v.slice(0, 10)}…</span></Tooltip> },
                ]}
              />
            )}
          </Card>
        </Col>

        <Col span={8}>
          <Card
            size="small" title="审计完整性校验"
            extra={<Button size="small" type="primary" icon={<SafetyOutlined />} loading={verify.isPending} onClick={() => verify.mutate()}>校验哈希链</Button>}
          >
            {!chain && <Alert type="info" showIcon message="点击「校验哈希链」从头重算全部审计记录的哈希，检测篡改与删除" />}
            {chain && (
              <div>
                <Alert
                  type={chain.intact ? "success" : "error"} showIcon style={{ marginBottom: 8 }}
                  message={chain.intact ? "哈希链完整" : `哈希链断裂于序号 ${chain.brokenAtSeq}`}
                  description={chain.intact ? undefined : chain.reason}
                />
                <Descriptions size="small" column={1} bordered>
                  <Descriptions.Item label="已校验记录数">{chain.checked}</Descriptions.Item>
                  <Descriptions.Item label="链头哈希"><span className="mono">{String(chain.headHash).slice(0, 24)}…</span></Descriptions.Item>
                </Descriptions>
                {chain.threatBoundary && (
                  <Alert type="warning" showIcon style={{ marginTop: 8 }} message="威胁边界说明" description={chain.threatBoundary} />
                )}
              </div>
            )}
          </Card>

          <Card size="small" title="系统运行状态" style={{ marginTop: 12 }}
            extra={<Button size="small" icon={<ReloadOutlined />} onClick={() => system.refetch()}>刷新</Button>}>
            {system.isLoading && <Skeleton active paragraph={{ rows: 4 }} />}
            {system.error && <Alert type="error" showIcon message={apiErrorMessage(system.error)} />}
            {system.data && (
              <div>
                <Space wrap style={{ marginBottom: 8 }}>
                  {Object.entries(system.data.dependencies as Record<string, string>).map(([k, v]) => (
                    <Tag key={k} color={v === "up" ? "green" : v === "disabled" ? "default" : "red"}>
                      {k}: {v}
                    </Tag>
                  ))}
                </Space>
                <Dividerless />
                <Descriptions size="small" column={1} bordered>
                  <Descriptions.Item label="环境">{system.data.env}</Descriptions.Item>
                  <Descriptions.Item label="投递队列">
                    {Object.entries(system.data.outbox as Record<string, number>).length === 0
                      ? "空"
                      : Object.entries(system.data.outbox as Record<string, number>).map(([k, v]) => `${k}:${v}`).join(" / ")}
                  </Descriptions.Item>
                </Descriptions>
                <div style={{ marginTop: 8 }}>
                  <Typography.Text strong style={{ fontSize: 12 }}>外部系统入口</Typography.Text>
                  <div style={{ marginTop: 4 }}>
                    <Space wrap size={4}>
                      {Object.entries(system.data.links as Record<string, string>).map(([k, v]) => (
                        <a key={k} href={v} target="_blank" rel="noreferrer"><Tag color="blue">{k}</Tag></a>
                      ))}
                    </Space>
                  </div>
                </div>
                <Collapse
                  size="small" style={{ marginTop: 8 }}
                  items={[{
                    key: "tables", label: "数据表规模",
                    children: (
                      <Table
                        rowKey="name" size="small" pagination={false} dataSource={system.data.tables}
                        columns={[{ title: "表", dataIndex: "name", render: (v: string) => <span className="mono">{v}</span> }, { title: "行数", dataIndex: "rows", width: 90 }]}
                      />
                    ),
                  }]}
                />
              </div>
            )}
          </Card>

          {canAdmin && (
            <Card size="small" title="运行维护（管理员）" style={{ marginTop: 12 }}>
              <Space direction="vertical" style={{ width: "100%" }}>
                <Button
                  block icon={<SyncOutlined />} loading={retryOutbox.isPending}
                  onClick={() => retryOutbox.mutate()}
                >
                  重投失败的异步消息
                </Button>
                <Button
                  block danger loading={rebuild.isPending}
                  onClick={() => Modal.confirm({
                    title: "重建特征滑动窗口缓存",
                    content: "将清空 Redis 中的窗口特征键，并按持久化事件按时间顺序重放重建。用于缓存丢失或与数据库不一致时的恢复。",
                    okText: "确认重建",
                    onOk: () => rebuild.mutateAsync(),
                  })}
                >
                  重建特征窗口缓存
                </Button>
                {outbox.data && (
                  <div style={{ marginTop: 8 }}>
                    <Typography.Text strong style={{ fontSize: 12 }}>可靠投递队列（Outbox）</Typography.Text>
                    <div style={{ marginTop: 4 }}>
                      {(outbox.data.byStatus ?? []).map((s: any) => (
                        <Tag key={s.status} color={s.status === "failed" ? "red" : s.status === "pending" ? "orange" : "green"}>
                          {s.status}: {s.count}
                        </Tag>
                      ))}
                      {(outbox.data.byStatus ?? []).length === 0 && <Tag>队列为空</Tag>}
                    </div>
                    {outbox.data.failed?.length > 0 && (
                      <Table
                        rowKey="id" size="small" style={{ marginTop: 6 }} pagination={false}
                        dataSource={outbox.data.failed}
                        columns={[
                          { title: "ID", dataIndex: "id", width: 60 },
                          { title: "主题", dataIndex: "topic" },
                          { title: "尝试", dataIndex: "attempts", width: 60 },
                          { title: "错误", dataIndex: "lastError", ellipsis: true },
                        ]}
                      />
                    )}
                  </div>
                )}
              </Space>
            </Card>
          )}
        </Col>
      </Row>
    </div>
  );
}

function Dividerless() {
  return <div style={{ height: 8 }} />;
}
