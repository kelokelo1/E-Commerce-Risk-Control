import { useMemo } from "react";
import { Link, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { Layout, Menu, Tag, Dropdown, Avatar, Space, Tooltip } from "antd";
import {
  DashboardOutlined, SafetyCertificateOutlined, SlidersOutlined, ExperimentOutlined,
  DatabaseOutlined, AuditOutlined, LogoutOutlined, UserOutlined, DeploymentUnitOutlined,
} from "@ant-design/icons";
import { useSession } from "../store/session";
import DashboardPage from "../pages/DashboardPage";
import CasesPage from "../pages/CasesPage";
import StrategyPage from "../pages/StrategyPage";
import LabPage from "../pages/LabPage";
import ModelsPage from "../pages/ModelsPage";
import AuditPage from "../pages/AuditPage";
import ChallengePage from "../pages/ChallengePage";
import NoPermission from "../pages/NoPermission";

const { Header, Sider, Content } = Layout;

export default function AppLayout() {
  const user = useSession((s) => s.user)!;
  const logout = useSession((s) => s.logout);
  const nav = useNavigate();
  const loc = useLocation();

  const items = useMemo(
    () => [
      { key: "/dashboard", icon: <DashboardOutlined />, label: <Link to="/dashboard">风控态势大盘</Link> },
      { key: "/cases", icon: <SafetyCertificateOutlined />, label: <Link to="/cases">审核工作台</Link> },
      { key: "/strategy", icon: <SlidersOutlined />, label: <Link to="/strategy">策略与规则配置</Link> },
      { key: "/lab", icon: <ExperimentOutlined />, label: <Link to="/lab">事件仿真测试</Link> },
      { key: "/challenge", icon: <DeploymentUnitOutlined />, label: <Link to="/challenge">二次验证管理</Link> },
      { key: "/models", icon: <DatabaseOutlined />, label: <Link to="/models">模型与回测</Link> },
      { key: "/audit", icon: <AuditOutlined />, label: <Link to="/audit">审计与运行</Link> },
    ],
    []
  );

  const selected = items.find((i) => loc.pathname.startsWith(i.key))?.key || "/dashboard";

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Header style={{ display: "flex", alignItems: "center", justifyContent: "space-between", paddingInline: 20, background: "#001529" }}>
        <Space size={12}>
          <span style={{ color: "#fff", fontSize: 17, fontWeight: 600 }}>电商风控系统</span>
          <Tag color="blue">实时决策 · 规则+模型双引擎</Tag>
        </Space>
        <Space size={16}>
          <Tooltip title="Swagger 接口文档">
            <a href="/docs" target="_blank" rel="noreferrer" style={{ color: "#8fb8e8" }}>API 文档</a>
          </Tooltip>
          <Dropdown
            menu={{
              items: [
                { key: "role", label: `当前角色：${user.roleLabel}`, disabled: true },
                { type: "divider" },
                {
                  key: "logout", icon: <LogoutOutlined />, label: "退出登录",
                  onClick: () => { logout(); nav("/login"); },
                },
              ],
            }}
          >
            <Space style={{ cursor: "pointer", color: "#fff" }}>
              <Avatar size="small" icon={<UserOutlined />} />
              <span>{user.displayName}</span>
              <Tag color="geekblue">{user.roleLabel}</Tag>
            </Space>
          </Dropdown>
        </Space>
      </Header>
      <Layout>
        <Sider width={216} theme="light" breakpoint="lg" collapsedWidth={64}>
          <Menu mode="inline" selectedKeys={[selected]} items={items} style={{ height: "100%", borderRight: 0 }} />
        </Sider>
        <Content style={{ padding: 16, overflow: "auto" }}>
          <Routes>
            <Route index element={<Navigate to="/dashboard" replace />} />
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/cases" element={<CasesPage />} />
            <Route path="/strategy" element={<StrategyPage />} />
            <Route path="/lab" element={<LabPage />} />
            <Route path="/challenge" element={<ChallengePage />} />
            <Route path="/models" element={<ModelsPage />} />
            <Route path="/audit" element={<AuditPage />} />
            <Route path="*" element={<NoPermission />} />
          </Routes>
        </Content>
      </Layout>
    </Layout>
  );
}
