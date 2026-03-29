import { useState } from "react";
import { Button, Card, Form, Input, Space, Typography, Divider, Alert, Tag } from "antd";
import { LockOutlined, UserOutlined } from "@ant-design/icons";
import { useNavigate } from "react-router-dom";
import { useSession } from "../store/session";

const DEMO = [
  { username: "reviewer", password: "Reviewer@123", label: "风控审核员", desc: "查看案件、证据与图谱，复核并处置" },
  { username: "strategist", password: "Strategist@123", label: "风控策略师", desc: "维护规则与名单，仿真与回测" },
  { username: "admin", password: "Admin@123", label: "系统管理员", desc: "运行配置、审计查询、系统健康" },
];

export default function LoginPage() {
  const login = useSession((s) => s.login);
  const nav = useNavigate();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (values: { username: string; password: string }) => {
    setLoading(true);
    setError(null);
    try {
      await login(values.username, values.password);
      nav("/dashboard", { replace: true });
    } catch (e: any) {
      setError(e?.response?.data?.error?.message || "登录失败，请检查用户名与口令");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={{ minHeight: "100vh", display: "flex", alignItems: "center", justifyContent: "center", background: "linear-gradient(135deg,#0b1e3a 0%,#123a6b 100%)" }}>
      <Card style={{ width: 880 }} styles={{ body: { padding: 0 } }}>
        <div style={{ display: "flex" }}>
          <div style={{ flex: 1, padding: 36, background: "#001529", color: "#fff", borderRadius: "8px 0 0 8px" }}>
            <Typography.Title level={3} style={{ color: "#fff", marginTop: 0 }}>电商风控系统</Typography.Title>
            <Typography.Paragraph style={{ color: "#a6b6cc", fontSize: 13 }}>
              面向电商业务的实时风险控制系统。覆盖羊毛党刷券、黄牛恶意囤货、
              虚假交易刷单、恶意退款索赔四类核心风险场景。
            </Typography.Paragraph>
            <ul style={{ color: "#a6b6cc", fontSize: 13, paddingLeft: 18, lineHeight: 2 }}>
              <li>五类事件实时接入与滑动窗口特征计算</li>
              <li>名单 + 规则 + 模型双引擎决策仲裁</li>
              <li>Pass / Challenge / Review / Reject 四类闭环</li>
              <li>关联实体图谱、案件协同处置与审计留痕</li>
            </ul>
          </div>
          <div style={{ flex: 1, padding: 36 }}>
            <Typography.Title level={4} style={{ marginTop: 0 }}>账号登录</Typography.Title>
            {error && <Alert type="error" message={error} showIcon style={{ marginBottom: 12 }} />}
            <Form layout="vertical" onFinish={submit} initialValues={{ username: "reviewer", password: "Reviewer@123" }}>
              <Form.Item name="username" label="用户名" rules={[{ required: true, message: "请输入用户名" }]}>
                <Input prefix={<UserOutlined />} placeholder="reviewer / strategist / admin" autoComplete="username" />
              </Form.Item>
              <Form.Item name="password" label="口令" rules={[{ required: true, message: "请输入口令" }]}>
                <Input.Password prefix={<LockOutlined />} autoComplete="current-password" />
              </Form.Item>
              <Button type="primary" htmlType="submit" loading={loading} block size="large">登录</Button>
            </Form>
            <Divider plain style={{ fontSize: 12, color: "#8c8c8c" }}>演示账号（点击自动填充）</Divider>
            <Space direction="vertical" size={6} style={{ width: "100%" }}>
              {DEMO.map((d) => (
                <div
                  key={d.username}
                  style={{ display: "flex", justifyContent: "space-between", alignItems: "center", cursor: "pointer", fontSize: 12, padding: "2px 0" }}
                  onClick={() => {
                    const form = document.querySelector("form");
                    const inputs = form?.querySelectorAll("input");
                    if (inputs && inputs.length >= 2) {
                      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!;
                      setter.call(inputs[0], d.username);
                      inputs[0].dispatchEvent(new Event("input", { bubbles: true }));
                      setter.call(inputs[1], d.password);
                      inputs[1].dispatchEvent(new Event("input", { bubbles: true }));
                    }
                  }}
                >
                  <Space>
                    <Tag color="blue">{d.label}</Tag>
                    <span className="mono">{d.username} / {d.password}</span>
                  </Space>
                  <span style={{ color: "#8c8c8c" }}>{d.desc}</span>
                </div>
              ))}
            </Space>
          </div>
        </div>
      </Card>
    </div>
  );
}
