/** 右上角齿轮打开的设置抽屉。 */
import { useEffect, useState } from "react";
import { Alert, Button, Drawer, Form, Input, InputNumber, Popconfirm, Segmented, Space, Switch, Table, Tabs, Typography, message } from "antd";
import SourcesPanel from "./SourcesPanel";
import UniversePanel from "./UniversePanel";
import { ApiOutlined } from "@ant-design/icons";
import { api } from "../api";

type Props = {
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
  onOpenData?: () => void;
};

type BnOk = { equity: number; available: number };

export default function SettingsDrawer({ open, onClose, onSaved, onOpenData }: Props) {
  const [form] = Form.useForm();
  const [meta, setMeta] = useState<any>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [pfErr, setPfErr] = useState("");
  const [llmTest, setLlmTest] = useState<{ prompt: string; reply: string; latency_ms: number } | null>(null);
  const [bnTesting, setBnTesting] = useState<"" | "testnet" | "mainnet">("");
  const [bnTest, setBnTest] = useState<Partial<Record<"testnet" | "mainnet", BnOk>>>({});
  const [tgTesting, setTgTesting] = useState(false);
  const [backups, setBackups] = useState<{ name: string; bytes: number; ok?: boolean }[]>([]);
  const [tab, setTab] = useState("model");
  const [bnSide, setBnSide] = useState<"testnet" | "mainnet">("testnet");
  const network = Form.useWatch("binance_network", form);
  const base = (Form.useWatch("llm_base_url", form) || "").replace(/\/$/, "");

  useEffect(() => {
    if (!open) return;
    setTab("model");
    setPfErr("");
    api.backups().then((d) => setBackups(d.items || [])).catch(() => setBackups([]));
    api.settings().then((s) => {
      setMeta(s);
      const net = (s.binance_network || "testnet") as "testnet" | "mainnet";
      setBnSide(net === "mainnet" ? "mainnet" : "testnet");
      form.setFieldsValue({
        llm_base_url: s.llm_base_url || "https://api.x.ai/v1",
        llm_model: s.llm_model || "grok-4.6",
        llm_reasoning_effort: s.llm_reasoning_effort || "high",
        llm_context_tokens: String(s.llm_context_tokens || 500000),
        llm_api_key: "",
        binance_network: net,
        binance_testnet_api_key: "",
        binance_testnet_api_secret: "",
        binance_mainnet_api_key: "",
        binance_mainnet_api_secret: "",
        i_understand_mainnet: s.i_understand_mainnet || "no",
        cycle_minutes: Number(s.cycle_minutes || 10),
        testnet_alloc_usdt: Number(s.testnet_alloc_usdt || 0),
        mainnet_alloc_usdt: Number(s.mainnet_alloc_usdt || 0),
        testnet_equity_target: Number(s.testnet_equity_target || 0),
        mainnet_equity_target: Number(s.mainnet_equity_target || 0),
        testnet_running: !!s.testnet_running,
        mainnet_running: !!s.mainnet_running,
        telegram_bot_token: "",
        telegram_chat_id: s.telegram_chat_id || "",
        desk_password: "",
      });
    });
  }, [open, form]);

  async function submit() {
    const v = await form.validateFields();
    setSaving(true);
    setPfErr("");
    try {
      const body: Record<string, string> = {
        llm_base_url: v.llm_base_url,
        llm_model: v.llm_model,
        llm_reasoning_effort: v.llm_reasoning_effort || "high",
        llm_context_tokens: String(v.llm_context_tokens || 500000),
        binance_network: v.binance_network,
        i_understand_mainnet: v.i_understand_mainnet || "no",
      };
      if (v.llm_api_key) body.llm_api_key = v.llm_api_key;
      if (v.binance_testnet_api_key) body.binance_testnet_api_key = v.binance_testnet_api_key;
      if (v.binance_testnet_api_secret) body.binance_testnet_api_secret = v.binance_testnet_api_secret;
      if (v.binance_mainnet_api_key) body.binance_mainnet_api_key = v.binance_mainnet_api_key;
      if (v.binance_mainnet_api_secret) body.binance_mainnet_api_secret = v.binance_mainnet_api_secret;
      if (v.telegram_bot_token) body.telegram_bot_token = v.telegram_bot_token;
      if (v.telegram_chat_id) body.telegram_chat_id = v.telegram_chat_id;
      if (v.desk_password) body.desk_password = v.desk_password;
      body.cycle_minutes = String(v.cycle_minutes ?? 10);
      body.testnet_alloc_usdt = String(v.testnet_alloc_usdt ?? 0);
      body.mainnet_alloc_usdt = String(v.mainnet_alloc_usdt ?? 0);
      body.testnet_equity_target = String(v.testnet_equity_target ?? 0);
      body.mainnet_equity_target = String(v.mainnet_equity_target ?? 0);
      await api.setup(body);
      try {
        if (v.testnet_running && !meta?.testnet_running) await api.start("testnet");
        if (!v.testnet_running && meta?.testnet_running) await api.stop("testnet");
        if (v.mainnet_running && !meta?.mainnet_running) await api.start("mainnet");
        if (!v.mainnet_running && meta?.mainnet_running) await api.stop("mainnet");
      } catch (e: any) {
        setPfErr(String(e.message || e));
        onSaved();
        return;
      }
      message.success("已保存");
      onSaved();
    } catch (e: any) {
      setPfErr(String(e.message || e));
    } finally {
      setSaving(false);
    }
  }

  async function testModel() {
    const v = await form.validateFields(["llm_base_url", "llm_model"]);
    const key = form.getFieldValue("llm_api_key");
    setTesting(true);
    setPfErr("");
    setLlmTest(null);
    try {
      const body: Record<string, string> = {
        prompt: "你好",
        llm_base_url: v.llm_base_url,
        llm_model: v.llm_model,
        reasoning_effort: form.getFieldValue("llm_reasoning_effort") || "high",
      };
      if (key) body.llm_api_key = key;
      const r = await api.testLlm(body);
      setLlmTest({ prompt: r.prompt, reply: r.reply, latency_ms: r.latency_ms });
      message.success("模型回复正常，可用于调度");
    } catch (e: any) {
      setPfErr(String(e.message || e));
    } finally {
      setTesting(false);
    }
  }

  async function testBinance(net: "testnet" | "mainnet") {
    const kName = net === "mainnet" ? "binance_mainnet_api_key" : "binance_testnet_api_key";
    const sName = net === "mainnet" ? "binance_mainnet_api_secret" : "binance_testnet_api_secret";
    const k = form.getFieldValue(kName);
    const s = form.getFieldValue(sName);
    setBnTesting(net);
    setPfErr("");
    try {
      const body: Record<string, string> = { binance_network: net };
      if (net === "mainnet") {
        if (k) body.binance_mainnet_api_key = k;
        if (s) body.binance_mainnet_api_secret = s;
      } else {
        if (k) body.binance_testnet_api_key = k;
        if (s) body.binance_testnet_api_secret = s;
      }
      const r = await api.testBinance(body);
      setBnTest((prev) => ({ ...prev, [net]: { equity: r.equity, available: r.available } }));
      message.success(`${net === "mainnet" ? "正式网" : "测试网"}账户读取正常`);
    } catch (e: any) {
      setPfErr(String(e.message || e));
    } finally {
      setBnTesting("");
    }
  }

  const modelPane = (
    <>
      <Typography.Paragraph type="secondary" className="hz-set-lead">
        模型走 Responses 协议。改完点右上角保存。密钥留空表示不改已保存的值。
      </Typography.Paragraph>
      <Form.Item label="Base URL" name="llm_base_url" rules={[{ required: true, message: "填写网关地址" }]}>
        <Input placeholder="https://api.x.ai/v1" />
      </Form.Item>
      <Typography.Text type="secondary" style={{ display: "block", marginTop: -12, marginBottom: 16 }}>
        将请求 {base || "…"}/responses
      </Typography.Text>
      <Form.Item label="模型名" name="llm_model" rules={[{ required: true }]}>
        <Input placeholder="grok-4.6" />
      </Form.Item>
      <Form.Item
        label="上下文窗口"
        name="llm_context_tokens"
        extra="按模型能力选档。只当打包上限，每轮大约塞 1–2 万 token，不会按窗口塞满。"
      >
        <Segmented
          block
          options={[
            { label: "128k", value: "128000" },
            { label: "256k", value: "256000" },
            { label: "500k", value: "500000" },
            { label: "1M", value: "1000000" },
          ]}
        />
      </Form.Item>
      <Form.Item
        label="推理等级"
        name="llm_reasoning_effort"
        extra="越高想得越久、越贵。grok-4.6 默认高，极高仅新模型支持。"
      >
        <Segmented
          block
          options={[
            { label: "低", value: "low" },
            { label: "中", value: "medium" },
            { label: "高", value: "high" },
            { label: "极高", value: "xhigh" },
          ]}
        />
      </Form.Item>
      <Form.Item
        label={meta?.has_llm_key ? `API Key（已保存 ${meta.llm_key_hint}，留空不改）` : "API Key"}
        name="llm_api_key"
      >
        <Input.Password placeholder="sk-…" autoComplete="off" />
      </Form.Item>
      <Button icon={<ApiOutlined />} loading={testing} onClick={testModel} style={{ marginBottom: 16 }}>
        测试模型（发「你好」）
      </Button>
      {llmTest ? (
        <Alert
          type="success"
          showIcon
          message={`已回复 · ${llmTest.latency_ms} ms`}
          description={
            <div>
              <div>问：{llmTest.prompt}</div>
              <div style={{ marginTop: 8, whiteSpace: "pre-wrap" }}>答：{llmTest.reply}</div>
            </div>
          }
        />
      ) : null}
    </>
  );

  const venuePane = (
    <>
      <Typography.Paragraph type="secondary" className="hz-set-lead">
        测试网和正式网密钥、资金、自动交易都分开。顶栏只切换看板看哪一边，两边可以同时跑。
      </Typography.Paragraph>
      <Form.Item label="看板当前看" name="binance_network" extra="只换页面数据。自动交易在下面分别开关。">
        <Segmented
          block
          options={[
            { label: "测试网", value: "testnet" },
            { label: "正式网", value: "mainnet" },
          ]}
        />
      </Form.Item>
      <div hidden={network !== "mainnet"}>
        <Form.Item label="正式网确认（填 yes）" name="i_understand_mainnet" extra="正式网用真金下单。">
          <Input placeholder="yes" />
        </Form.Item>
      </div>
      <Form.Item label="正在配置">
        <Segmented
          block
          value={bnSide}
          onChange={(v) => setBnSide(String(v) as "testnet" | "mainnet")}
          options={[
            { label: "测试网账户", value: "testnet" },
            { label: "正式网账户", value: "mainnet" },
          ]}
        />
      </Form.Item>
      <div hidden={bnSide !== "testnet"}>
        <Form.Item
          label={meta?.has_testnet_keys ? `API Key（已保存 ${meta.testnet_key_hint}，留空不改）` : "API Key"}
          name="binance_testnet_api_key"
        >
          <Input autoComplete="off" placeholder="币安期货测试网 Key" />
        </Form.Item>
        <Form.Item
          label={meta?.has_testnet_keys ? "Secret（已保存，留空不改）" : "Secret（不会回显）"}
          name="binance_testnet_api_secret"
        >
          <Input.Password autoComplete="off" />
        </Form.Item>
        <Button loading={bnTesting === "testnet"} onClick={() => testBinance("testnet")} style={{ marginBottom: 12 }}>
          测试测试网账户
        </Button>
        {bnTest.testnet ? (
          <Alert
            type="success"
            showIcon
            style={{ marginBottom: 16 }}
            message="测试网账户正常"
            description={`权益 ${Number(bnTest.testnet.equity).toFixed(2)} · 可用 ${Number(bnTest.testnet.available).toFixed(2)}`}
          />
        ) : null}
        <Form.Item
          label="分配给 AI 的资金（USDT）"
          name="testnet_alloc_usdt"
          extra="0 表示测试网账户全部给 AI。填 500 则最多用 500 做保证金。"
        >
          <InputNumber min={0} step={50} style={{ width: "100%" }} />
        </Form.Item>
        <Form.Item label="测试网权益目标" name="testnet_equity_target" extra="做到这个数就全平并停测试网。0 不启用。">
          <InputNumber min={0} step={100} style={{ width: "100%" }} />
        </Form.Item>
        <Form.Item label="测试网自动交易" name="testnet_running" valuePropName="checked">
          <Switch checkedChildren="运行" unCheckedChildren="关闭" />
        </Form.Item>
      </div>
      <div hidden={bnSide !== "mainnet"}>
        <Form.Item
          label={meta?.has_mainnet_keys ? `API Key（已保存 ${meta.mainnet_key_hint}，留空不改）` : "API Key"}
          name="binance_mainnet_api_key"
        >
          <Input autoComplete="off" placeholder="币安期货正式网 Key" />
        </Form.Item>
        <Form.Item
          label={meta?.has_mainnet_keys ? "Secret（已保存，留空不改）" : "Secret（不会回显）"}
          name="binance_mainnet_api_secret"
        >
          <Input.Password autoComplete="off" />
        </Form.Item>
        <Button loading={bnTesting === "mainnet"} onClick={() => testBinance("mainnet")} style={{ marginBottom: 12 }}>
          测试正式网账户
        </Button>
        {bnTest.mainnet ? (
          <Alert
            type="success"
            showIcon
            style={{ marginBottom: 16 }}
            message="正式网账户正常"
            description={`权益 ${Number(bnTest.mainnet.equity).toFixed(2)} · 可用 ${Number(bnTest.mainnet.available).toFixed(2)}`}
          />
        ) : null}
        <Form.Item
          label="分配给 AI 的资金（USDT）"
          name="mainnet_alloc_usdt"
          extra="账户有 2000 只想让 AI 用 500，这里填 500。其余保证金模型动不了。0 表示不限制。"
        >
          <InputNumber min={0} step={50} style={{ width: "100%" }} />
        </Form.Item>
        <Form.Item label="正式网权益目标" name="mainnet_equity_target" extra="做到这个数就全平并停正式网。0 不启用。">
          <InputNumber min={0} step={100} style={{ width: "100%" }} />
        </Form.Item>
        <Form.Item label="正式网自动交易" name="mainnet_running" valuePropName="checked" extra="打开即对真金账户下单。可与测试网同时运行。">
          <Switch checkedChildren="运行" unCheckedChildren="关闭" />
        </Form.Item>
      </div>
    </>
  );

  const systemPane = (
    <>
      <Typography.Title level={5} style={{ marginTop: 0 }}>
        交易节奏
      </Typography.Title>
      <Typography.Paragraph type="secondary">
        按间隔跑例行决策，新闻或结构异动会提前叫醒。仓位纪律改不了：单笔约 {((Number(meta?.risk_pct) || 0.01) * 100).toFixed(1)}%
        本金，杠杆上限 {Number(meta?.max_leverage) || 8}x，最多 {Number(meta?.max_positions) || 4} 个仓，开仓必须带价格止损。
      </Typography.Paragraph>
      <Form.Item label="例行决策间隔（分钟）" name="cycle_minutes" extra="两网共用。保存后调度器马上按新间隔跑。">
        <InputNumber min={1} max={60} style={{ width: "100%" }} />
      </Form.Item>

      <Typography.Title level={5}>Telegram</Typography.Title>
      <Typography.Paragraph type="secondary">启动、停止、开平仓、熔断、保护失败会推一条。不填则不发。</Typography.Paragraph>
      <Form.Item label={meta?.has_telegram ? "Bot Token（已保存，留空不改）" : "Bot Token"} name="telegram_bot_token">
        <Input.Password placeholder="留空不改" autoComplete="off" />
      </Form.Item>
      <Form.Item label="Chat ID" name="telegram_chat_id">
        <Input placeholder="数字 chat_id" />
      </Form.Item>
      <Button
        loading={tgTesting}
        style={{ marginBottom: 24 }}
        onClick={async () => {
          setTgTesting(true);
          try {
            await api.telegramTest({
              telegram_bot_token: form.getFieldValue("telegram_bot_token") || undefined,
              telegram_chat_id: form.getFieldValue("telegram_chat_id") || undefined,
            });
            message.success("已发出测试消息");
          } catch (e: any) {
            message.error(String(e.message || e));
          } finally {
            setTgTesting(false);
          }
        }}
      >
        测试 Telegram
      </Button>

      <Typography.Title level={5}>管理密码</Typography.Title>
      <Typography.Paragraph type="secondary">
        游客只能看展示页。本机未设密码也可进后台；部署到服务器必须设。
      </Typography.Paragraph>
      <Form.Item
        label={meta?.has_desk_password ? "管理密码（已设置，留空不改）" : "管理密码"}
        name="desk_password"
      >
        <Input.Password autoComplete="new-password" placeholder={meta?.has_desk_password ? "留空不改" : "上线必填"} />
      </Form.Item>

      <Typography.Title level={5}>本地日记</Typography.Title>
      <Popconfirm
        title="清空本地决策、成交、复盘日记？不会改币安账户余额。"
        onConfirm={async () => {
          await api.reset();
          message.success("日记已清空");
          onSaved();
        }}
      >
        <Button danger>清空本地日记</Button>
      </Popconfirm>

      <Typography.Title level={5} style={{ marginTop: 24 }}>
        备份
      </Typography.Title>
      <Typography.Paragraph type="secondary">
        每 6 小时热备份到 data/backups/，只留最近 8 份。恢复默认写到 aibi.db.restored，不覆盖正在用的库。
      </Typography.Paragraph>
      <Table
        size="small"
        rowKey="name"
        pagination={false}
        dataSource={backups.slice(0, 6)}
        locale={{ emptyText: "还没有备份" }}
        columns={[
          { title: "文件", dataIndex: "name", ellipsis: true },
          { title: "完整", dataIndex: "ok", width: 64, render: (v: boolean) => (v ? "是" : "否") },
          {
            title: "",
            width: 88,
            render: (_: unknown, row: { name: string }) => (
              <Button
                size="small"
                onClick={async () => {
                  try {
                    const r = await api.restoreBackup(row.name, false);
                    message.success(r.note || "已写出 .restored");
                  } catch (e: any) {
                    message.error(String(e.message || e));
                  }
                }}
              >
                恢复副本
              </Button>
            ),
          },
        ]}
      />
    </>
  );

  return (
    <Drawer
      title="设置"
      size="large"
      open={open}
      destroyOnHidden
      onClose={onClose}
      extra={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" loading={saving} onClick={submit}>
            保存并检测
          </Button>
        </Space>
      }
    >
      {pfErr ? <Alert type="error" showIcon style={{ marginBottom: 12 }} message={pfErr} /> : null}
      <Form form={form} layout="vertical" requiredMark={false} preserve>
        <Tabs
          className="hz-set-tabs"
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: "model", label: "模型", children: modelPane },
            { key: "binance", label: "币安", children: venuePane },
            { key: "universe", label: "品种", children: <UniversePanel active={open && tab === "universe"} /> },
            { key: "news", label: "新闻", children: <SourcesPanel onOpenFull={onOpenData} /> },
            { key: "system", label: "系统", children: systemPane },
          ]}
        />
      </Form>
    </Drawer>
  );
}
