/** /desk：已登录进管理台，否则要密码。 */
import { useEffect, useState } from "react";
import { Alert, Button, Card, Form, Input, Spin, Typography, message } from "antd";
import App from "./App";
import { api } from "./api";
import { BRAND } from "./brand";

type Me = { role: string; auth_required: boolean; loopback: boolean };

export default function DeskGate() {
  const [me, setMe] = useState<Me | null>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    api
      .me()
      .then(setMe)
      .catch((e: any) => setErr(String(e.message || e)));
  }, []);

  if (err) {
    return (
      <div className="hz-login">
        <Alert type="error" showIcon message={err} />
      </div>
    );
  }
  if (!me) {
    return (
      <div className="hz-login">
        <Spin size="large" tip="核对身份" />
      </div>
    );
  }
  if (me.role === "owner") return <App />;
  return <LoginForm me={me} onOk={(next) => setMe(next)} />;
}

function LoginForm({ me, onOk }: { me: Me; onOk: (m: Me) => void }) {
  const [busy, setBusy] = useState(false);

  async function submit(v: { password: string }) {
    setBusy(true);
    try {
      await api.login(v.password);
      const next = await api.me();
      message.success("已进入管理台");
      onOk(next);
    } catch (e: any) {
      message.error(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="hz-login">
      <Card className="hz-login-card">
        <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 16 }}>
          <img className="brand-logo" src={BRAND.logo} alt={BRAND.name} />
          <div>
            <Typography.Title level={4} style={{ margin: 0 }}>
              {BRAND.name} 管理台
            </Typography.Title>
            <Typography.Text type="secondary">配置、启停、平仓需要密码</Typography.Text>
          </div>
        </div>
        {!me.auth_required ? (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            message="还没有设置管理密码"
            description="当前访问不是本机直连，后台已锁住。请在服务器本机打开管理台，或在 .env 里填写 DESK_PASSWORD。"
          />
        ) : (
          <Form layout="vertical" onFinish={submit}>
            <Form.Item name="password" label="管理密码" rules={[{ required: true, message: "请输入密码" }]}>
              <Input.Password autoFocus autoComplete="current-password" />
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={busy} block>
              进入
            </Button>
          </Form>
        )}
        <Button type="link" href="/" style={{ paddingLeft: 0, marginTop: 12 }}>
          返回展示页
        </Button>
      </Card>
    </div>
  );
}
