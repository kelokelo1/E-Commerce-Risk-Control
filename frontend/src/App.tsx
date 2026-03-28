import { useEffect } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { Spin } from "antd";
import { useSession } from "./store/session";
import AppLayout from "./layout/AppLayout";
import LoginPage from "./pages/LoginPage";
import { TOKEN_KEY } from "./api/client";

function RequireAuth({ children }: { children: JSX.Element }) {
  const user = useSession((s) => s.user);
  const loading = useSession((s) => s.loading);
  const restore = useSession((s) => s.restore);
  const location = useLocation();
  const hasToken = !!localStorage.getItem(TOKEN_KEY);

  useEffect(() => {
    if (hasToken && !user) void restore();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasToken]);

  if (!hasToken) return <Navigate to="/login" state={{ from: location }} replace />;
  if (!user) {
    return (
      <div style={{ display: "flex", justifyContent: "center", alignItems: "center", height: "100vh" }}>
        <Spin size="large" tip={loading ? "正在登录…" : "正在加载会话…"}>
          <div style={{ padding: 24 }} />
        </Spin>
      </div>
    );
  }
  return children;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        path="/*"
        element={
          <RequireAuth>
            <AppLayout />
          </RequireAuth>
        }
      />
    </Routes>
  );
}
