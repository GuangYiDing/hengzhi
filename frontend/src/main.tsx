/** 入口：游客看展示，本机/登录后进管理台。 */
import React, { useEffect, useState } from "react";
import ReactDOM from "react-dom/client";
import { ConfigProvider, Spin } from "antd";
import zhCN from "antd/locale/zh_CN";
import App from "./App";
import DeskGate from "./DeskGate";
import PublicBoard from "./PublicBoard";
import { api } from "./api";
import { theme } from "./theme";
import "./styles.css";

function Home() {
  const [me, setMe] = useState<{ role: string } | null>(null);
  useEffect(() => {
    api.me().then(setMe).catch(() => setMe({ role: "guest" }));
  }, []);
  if (!me) {
    return (
      <div style={{ display: "grid", placeItems: "center", height: "100vh" }}>
        <Spin size="large" />
      </div>
    );
  }
  if (me.role === "owner") return <App />;
  return <PublicBoard />;
}

function Root() {
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  if (path === "/view") return <PublicBoard preview />;
  if (path === "/desk") return <DeskGate />;
  return <Home />;
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ConfigProvider locale={zhCN} theme={theme}>
      <Root />
    </ConfigProvider>
  </React.StrictMode>
);
