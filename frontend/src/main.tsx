import React, { useEffect } from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ConfigProvider, App as AntApp } from "antd";
import zhCN from "antd/locale/zh_CN";
import dayjs from "dayjs";
import "dayjs/locale/zh-cn";
import App from "./App";
import { registerStaticApi } from "./api/notify";
import "./styles.css";

dayjs.locale("zh-cn");

/** 把 <App> 内部的 message/modal/notification 实例注册给非组件代码使用。 */
function StaticApiBridge() {
  const { message, modal, notification } = AntApp.useApp();
  useEffect(() => {
    registerStaticApi({ message, modal, notification });
  }, [message, modal, notification]);
  return null;
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false, staleTime: 5000 },
  },
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <ConfigProvider
        locale={zhCN}
        theme={{
          token: { colorPrimary: "#1668dc", borderRadius: 6 },
        }}
      >
        <AntApp>
          <StaticApiBridge />
          <BrowserRouter>
            <App />
          </BrowserRouter>
        </AntApp>
      </ConfigProvider>
    </QueryClientProvider>
  </React.StrictMode>
);
