import { Button, Card, InputNumber, Select, Space, Tag, Tooltip } from "antd";
import { DeleteOutlined, PlusOutlined, BranchesOutlined } from "@ant-design/icons";

export interface ConditionNode {
  op?: "AND" | "OR" | "NOT";
  children?: ConditionNode[];
  field?: string;
  operator?: string;
  value?: unknown;
}

export interface ConditionField {
  name: string;
  label: string;
  valueType: string;
  entity: string;
  window?: string | null;
}

const OPERATORS: { value: string; label: string; nullary?: boolean; numericOnly?: boolean }[] = [
  { value: "eq", label: "等于 ==" },
  { value: "ne", label: "不等于 !=" },
  { value: "gt", label: "大于 >", numericOnly: true },
  { value: "gte", label: "大于等于 >=", numericOnly: true },
  { value: "lt", label: "小于 <", numericOnly: true },
  { value: "lte", label: "小于等于 <=", numericOnly: true },
  { value: "in", label: "属于 in" },
  { value: "not_in", label: "不属于 not in" },
  { value: "contains", label: "包含 contains" },
  { value: "not_contains", label: "不包含 not contains" },
  { value: "exists", label: "存在 exists", nullary: true },
  { value: "not_exists", label: "不存在 not exists", nullary: true },
];

const OP_SYMBOL: Record<string, string> = {
  eq: "==", ne: "!=", gt: ">", gte: ">=", lt: "<", lte: "<=",
  in: "in", not_in: "not in", contains: "contains", not_contains: "not contains",
  exists: "exists", not_exists: "not exists",
};

const NUMERIC_TYPES = new Set(["int", "decimal", "ratio"]);
const COLLECTION_OPS = new Set(["in", "not_in", "contains", "not_contains"]);
const NULLARY_OPS = new Set(["exists", "not_exists"]);

export function renderExpr(node: ConditionNode): string {
  if (!node) return "";
  if (node.op) {
    const parts = (node.children || []).map(renderExpr);
    if (node.op === "NOT") return `NOT (${parts[0] ?? ""})`;
    return `(${parts.join(` ${node.op} `)})`;
  }
  if (NULLARY_OPS.has(node.operator || "")) return `${node.field} ${OP_SYMBOL[node.operator!]}`;
  const v = node.value;
  const shown = Array.isArray(v) ? `[${v.map((x) => JSON.stringify(x)).join(", ")}]` : JSON.stringify(v);
  return `${node.field} ${OP_SYMBOL[node.operator || ""] || node.operator} ${shown}`;
}

function defaultLeaf(fields: ConditionField[]): ConditionNode {
  const f = fields[0];
  return { field: f?.name, operator: "gte", value: NUMERIC_TYPES.has(f?.valueType || "") ? 1 : "" };
}

function defaultGroup(): ConditionNode {
  return { op: "AND", children: [] };
}

function updateAt(node: ConditionNode, path: number[], next: ConditionNode | null, root: ConditionNode): ConditionNode {
  if (path.length === 0) return next as ConditionNode;
  const clone: ConditionNode = { ...node, children: [...(node.children || [])] };
  const [head, ...rest] = path;
  const child = clone.children![head];
  if (rest.length === 0) {
    if (next === null) clone.children!.splice(head, 1);
    else clone.children![head] = next;
  } else {
    clone.children![head] = updateAt(child, rest, next, root);
  }
  return clone;
}

function NodeEditor({
  node, path, fields, readOnly, onChange,
}: {
  node: ConditionNode;
  path: number[];
  fields: ConditionField[];
  readOnly?: boolean;
  onChange: (path: number[], next: ConditionNode | null) => void;
}) {
  if (node.op) {
    const isNot = node.op === "NOT";
    return (
      <Card
        size="small"
        style={{ marginBottom: 8, borderLeft: `3px solid ${isNot ? "#faad14" : "#1668dc"}` }}
        styles={{ body: { padding: 10 } }}
      >
        <Space size={8} wrap style={{ marginBottom: 8 }}>
          <Select
            size="small"
            value={node.op}
            disabled={readOnly}
            style={{ width: 96 }}
            onChange={(v) => onChange(path, { ...node, op: v })}
            options={[
              { value: "AND", label: "全部满足 AND" },
              { value: "OR", label: "任一满足 OR" },
              { value: "NOT", label: "取反 NOT" },
            ]}
          />
          {!readOnly && !(isNot && (node.children || []).length >= 1) && (
            <Button size="small" icon={<PlusOutlined />} onClick={() => onChange(path, { ...node, children: [...(node.children || []), defaultLeaf(fields)] })}>
              条件
            </Button>
          )}
          {!readOnly && !isNot && (
            <Button size="small" icon={<BranchesOutlined />} onClick={() => onChange(path, { ...node, children: [...(node.children || []), defaultGroup()] })}>
              分组
            </Button>
          )}
          {!readOnly && path.length > 0 && (
            <Button size="small" danger icon={<DeleteOutlined />} onClick={() => onChange(path, null)}>删除分组</Button>
          )}
        </Space>
        {(node.children || []).length === 0 && (
          <div style={{ color: "#bfbfbf", fontSize: 12 }}>该分组还没有条件，请点击「条件」添加。</div>
        )}
        {(node.children || []).map((child, i) => (
          <NodeEditor key={i} node={child} path={[...path, i]} fields={fields} readOnly={readOnly} onChange={onChange} />
        ))}
      </Card>
    );
  }

  const spec = fields.find((f) => f.name === node.field);
  const numeric = NUMERIC_TYPES.has(spec?.valueType || "");
  const nullary = NULLARY_OPS.has(node.operator || "");
  const collection = COLLECTION_OPS.has(node.operator || "");
  const enumValues = spec?.valueType === "enum" ? (spec as ConditionField & { values?: string[] }).values : undefined;

  return (
    <Space size={6} wrap style={{ marginBottom: 6 }}>
      <Select
        size="small"
        showSearch
        optionFilterProp="label"
        style={{ width: 280 }}
        disabled={readOnly}
        value={node.field}
        onChange={(v) => onChange(path, { ...node, field: v })}
        options={fields.map((f) => ({
          value: f.name,
          label: `${f.label}（${f.name}）`,
        }))}
      />
      <Select
        size="small"
        style={{ width: 148 }}
        disabled={readOnly}
        value={node.operator}
        onChange={(v) => onChange(path, { ...node, operator: v, value: NULLARY_OPS.has(v) ? undefined : node.value })}
        options={OPERATORS.filter((o) => !o.numericOnly || numeric).map((o) => ({ value: o.value, label: o.label }))}
      />
      {!nullary && collection && (
        <Select
          size="small"
          mode="tags"
          style={{ minWidth: 220 }}
          disabled={readOnly}
          placeholder="输入后回车添加"
          value={Array.isArray(node.value) ? (node.value as (string | number)[]) : []}
          onChange={(v) => onChange(path, { ...node, value: v })}
        />
      )}
      {!nullary && !collection && numeric && (
        <InputNumber
          size="small"
          style={{ width: 140 }}
          disabled={readOnly}
          value={typeof node.value === "number" ? node.value : undefined}
          onChange={(v) => onChange(path, { ...node, value: v ?? 0 })}
        />
      )}
      {!nullary && !collection && !numeric && enumValues && (
        <Select
          size="small"
          style={{ width: 200 }}
          disabled={readOnly}
          value={node.value as string}
          onChange={(v) => onChange(path, { ...node, value: v })}
          options={enumValues.map((v) => ({ value: v, label: v }))}
        />
      )}
      {!nullary && !collection && !numeric && !enumValues && (
        <Select
          size="small"
          style={{ width: 200 }}
          disabled={readOnly}
          value={node.value as string}
          onChange={(v) => onChange(path, { ...node, value: v })}
          options={[
            { value: "success", label: "success" },
            { value: "fail", label: "fail" },
          ]}
        />
      )}
      {!readOnly && path.length > 0 && (
        <Button size="small" type="text" danger icon={<DeleteOutlined />} onClick={() => onChange(path, null)} />
      )}
    </Space>
  );
}

export default function ConditionBuilder({
  value, onChange, fields, readOnly,
}: {
  value: ConditionNode;
  onChange: (v: ConditionNode) => void;
  fields: ConditionField[];
  readOnly?: boolean;
}) {
  const root: ConditionNode = value && (value.op || value.field) ? value : { op: "AND", children: [] };

  const handle = (path: number[], next: ConditionNode | null) => {
    if (path.length === 0) {
      onChange(next ?? { op: "AND", children: [] });
      return;
    }
    const updated = updateAt(root, path, next, root);
    // 根节点被清空时保证仍有合法结构
    onChange(updated.op || updated.field ? updated : { op: "AND", children: [] });
  };

  return (
    <div>
      <NodeEditor node={root} path={[]} fields={fields} readOnly={readOnly} onChange={handle} />
      <div style={{ marginTop: 8, background: "#fafafa", padding: "8px 10px", borderRadius: 4 }}>
        <Space size={6} wrap>
          <Tag color="blue">表达式预览</Tag>
          <span className="mono">{renderExpr(root) || "（空条件）"}</span>
        </Space>
        <div style={{ color: "#8c8c8c", fontSize: 12, marginTop: 4 }}>
          条件使用受限 JSON 结构表达，仅支持白名单内字段与操作符，系统不提供任意脚本执行入口。
        </div>
      </div>
      <Tooltip title="支持 AND / OR / NOT 嵌套，最大深度 5 层、节点数 60 个">
        <span style={{ fontSize: 12, color: "#bfbfbf" }}>嵌套限制：深度 ≤ 5，节点 ≤ 60</span>
      </Tooltip>
    </div>
  );
}
