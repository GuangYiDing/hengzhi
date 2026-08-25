/** 衡知总览：所有区块可点、可操作。 */
import { useEffect, useMemo, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Col,
  Descriptions,
  Drawer,
  Empty,
  Layout,
  Modal,
  Row,
  Space,
  Spin,
  Table,
  Segmented,
  Tabs,
  Tag,
  Tooltip,
  Typography,
  message,
} from "antd";
import {
  DatabaseOutlined,
  EyeOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  SettingOutlined,
  StopOutlined,
} from "@ant-design/icons";
import DecisionDetail from "./components/DecisionDetail";
import DataModal from "./components/DataModal";
import LiveCollect from "./components/LiveCollect";
import MemoryList from "./components/MemoryList";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { api } from "./api";
import { BRAND } from "./brand";
import CoinDrawer from "./components/CoinDrawer";
import SettingsDrawer from "./components/SettingsDrawer";
import type { AppEventRow, Desk, Decision, FillRow, PositionRow, ReviewRow } from "./types";
import {
  actionOutcomePrefix,
  decisionKindLabel,
  decisionKindText,
  emptyDecisionText,
  isPredictDecision,
} from "./decisionStatus";
import { useVisiblePoll } from "./useVisiblePoll";

const { Header, Content } = Layout;

export default function App() {
  const [desk, setDesk] = useState<Desk | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [dataOpen, setDataOpen] = useState(false);
  const [extra, setExtra] = useState<Record<string, unknown>>({});
  const [tab, setTab] = useState("decisions");
  const [pos, setPos] = useState<any | null>(null);
  const [decision, setDecision] = useState<Decision | null>(null);
  const [review, setReview] = useState<ReviewRow | null>(null);
  const [coin, setCoin] = useState<string | null>(null);
  const [authRequired, setAuthRequired] = useState(false);
  const [predictOpen, setPredictOpen] = useState(false);
  const [predictBusy, setPredictBusy] = useState(false);
  const [predictView, setPredictView] = useState<Decision | null>(null);
  const [predictErr, setPredictErr] = useState("");

  async function refreshDesk() {
    try {
      const d = await api.desk();
      setDesk(d);
      setErr("");
    } catch (e: any) {
      setErr(String(e.message || e));
    }
  }

  async function refresh() {
    await refreshDesk();
  }

  useVisiblePoll(refreshDesk, 8000);

  useEffect(() => {
    api.me().then((m) => setAuthRequired(!!m.auth_required)).catch(() => {});
  }, []);

  useEffect(() => {
    if (!desk) return;
    loadTab(tab);
  }, [tab, desk?.trader?.cycle_count]);

  function loadTab(key: string) {
    if (key === "decisions") api.decisions().then((x) => setExtra((s) => ({ ...s, decisions: x })));
    if (key === "fills") api.fills().then((x) => setExtra((s) => ({ ...s, fills: x })));
    if (key === "reviews") api.reviews().then((x) => setExtra((s) => ({ ...s, reviews: x })));
    if (key === "news") api.news().then((x) => setExtra((s) => ({ ...s, news: x })));
    if (key === "memory") api.memories().then((x) => setExtra((s) => ({ ...s, memories: x })));
    if (key === "factors") api.factors().then((x) => setExtra((s) => ({ ...s, factors: x })));
    if (key === "events") api.events().then((x) => setExtra((s) => ({ ...s, events: x })));
  }

  const curve = useMemo(() => {
    if (!desk) return [];
    const arr = desk.equity_curve || [];
    const b0 = arr.find((x) => x.btc_mark)?.btc_mark;
    const e0 = arr[0]?.equity || desk.account.equity || 0;
    return arr.map((p) => ({
      t: (p.t || "").slice(11, 16),
      aibi: p.equity,
      btc: b0 && p.btc_mark ? e0 * (p.btc_mark / b0) : null,
    }));
  }, [desk]);

  async function act(fn: () => Promise<unknown>, okText?: string) {
    setBusy(true);
    try {
      await fn();
      if (okText) message.success(okText);
      await refresh();
      loadTab(tab);
    } catch (e: any) {
      message.error(String(e.message || e));
    } finally {
      setBusy(false);
    }
  }

  function ask(opts: {
    title: string;
    content: string;
    okText?: string;
    danger?: boolean;
    run: () => Promise<unknown>;
    okMsg?: string;
  }) {
    Modal.confirm({
      title: opts.title,
      content: opts.content,
      okText: opts.okText || "确认",
      cancelText: "取消",
      centered: true,
      okButtonProps: opts.danger ? { danger: true } : undefined,
      onOk: () => act(opts.run, opts.okMsg),
    });
  }

  if (!desk) {
    return (
      <div style={{ display: "grid", placeItems: "center", height: "100vh" }}>
        <Spin size="large" tip="加载总览" />
      </div>
    );
  }

  const acc = desk.account;
  const running = desk.trader.running;
  const mainnet = desk.trader.network === "mainnet";
  const needCfg = desk.duty && (!desk.duty.has_llm || !desk.duty.has_binance);
  const desks = desk.desks || {};
  const latestDecision = desk.latest_decision;

  async function openDecision(row: Decision | null) {
    if (!row) return;
    setDecision(row);
    if (row.user_prompt != null || !row.id) return;
    try {
      setDecision((await api.decision(row.id)) as Decision);
    } catch {
      /* 列表摘要足够看 thought */
    }
  }

  async function openPredict(refreshNow = true) {
    setPredictOpen(true);
    setPredictErr("");
    let last: Decision | null = latestDecision?.kind === "predict" ? latestDecision : null;
    if (!last) {
      try {
        const rows = (await api.decisions()) as Decision[];
        last = rows.find((d) => d.kind === "predict") || null;
      } catch {
        last = null;
      }
    }
    if (last) setPredictView(last);
    if (!refreshNow) return;
    setPredictBusy(true);
    try {
      const r = (await api.predictOnce()) as {
        ok?: boolean;
        error?: string;
        cycle?: number;
        thought?: string;
        accepted?: Decision["accepted"];
        rejected?: Decision["rejected"];
        decision_id?: number;
        latency_ms?: number | null;
      };
      if (r?.error === "skipped_overlap") {
        setPredictErr("上一轮还在跑。下面是已有预测。");
      } else if (r?.ok === false) {
        setPredictErr(r.error || "预测失败");
      } else {
        setPredictView({
          id: r.decision_id || last?.id || 0,
          cycle: r.cycle || last?.cycle || 0,
          kind: "predict",
          thought: r.thought || "",
          book: (r as { book?: Decision["book"] }).book || last?.book || [],
          actions: [],
          accepted: r.accepted || [],
          rejected: r.rejected || [],
          latency_ms: r.latency_ms ?? null,
          ts: new Date().toISOString(),
        });
        await refresh();
      }
    } catch (e: any) {
      setPredictErr(String(e.message || e));
    } finally {
      setPredictBusy(false);
    }
  }

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Header className="hz-header">
        <div className="hz-shell hz-header-bar">
          <div className="hz-brand" onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}>
            <img className="brand-logo" src={BRAND.logo} alt={BRAND.name} />
            <div className="aibi-header-title">
              <div className="name">{BRAND.name}</div>
              <div className="sub">{BRAND.slogan}</div>
            </div>
          </div>
          <div className="hz-header-actions">
            <div className="hz-actions-main">
              {!running ? (
                <Button
                  type="primary"
                  icon={<PlayCircleOutlined />}
                  loading={busy && !running}
                  onClick={() =>
                    ask({
                      title: "启动交易？",
                      content: startTradingCopy(desk, mainnet),
                      okText: mainnet ? "确认启动交易（正式网）" : "确认启动交易",
                      danger: mainnet,
                      run: () => api.start(),
                      okMsg: "交易已启动",
                    })
                  }
                >
                  启动交易
                </Button>
              ) : (
                <Button
                  icon={<PauseCircleOutlined />}
                  onClick={() =>
                    ask({
                      title: "停止交易？",
                      content: "停止后模型不再下单。信息采集继续。已有仓位会保留。",
                      okText: "确认停止交易",
                      run: () => api.stop(),
                      okMsg: "交易已停止",
                    })
                  }
                >
                  停止交易
                </Button>
              )}
              <Button icon={<EyeOutlined />} loading={predictBusy} onClick={() => openPredict(true)}>
                预测
              </Button>
              <Button
                danger
                icon={<StopOutlined />}
                loading={busy}
                onClick={() =>
                  ask({
                    title: "平掉全部仓位？",
                    content: mainnet
                      ? "正式网将按市价真实平掉全部仓位，并停止自动决策。若部分品种失败，会列出未平品种。"
                      : "将按市价平掉全部仓位，并停止自动决策。若部分品种失败，会列出未平品种。",
                    okText: mainnet ? "确认平仓（正式网）" : "确认平仓",
                    danger: true,
                    run: async () => {
                      const r = (await api.flatten()) as { failed?: { symbol?: string }[] };
                      if (r?.failed?.length) {
                        throw new Error(`已停止。未平：${r.failed.map((x) => x.symbol).join("、")}`);
                      }
                      return r;
                    },
                    okMsg: "已平仓并停止",
                  })
                }
              >
                平仓
              </Button>
            </div>
            <div className="hz-actions-more">
              <Tooltip title="数据与因子">
                <Button type="text" icon={<DatabaseOutlined />} onClick={() => setDataOpen(true)}>
                  数据
                </Button>
              </Tooltip>
              <Button type="text" href="/view">
                展示
              </Button>
              {authRequired ? (
                <Button
                  type="text"
                  onClick={() =>
                    api.logout().then(() => {
                      window.location.href = "/";
                    })
                  }
                >
                  退出
                </Button>
              ) : null}
              <Tooltip title="设置">
                <Button type="text" shape="circle" icon={<SettingOutlined />} onClick={() => setSettingsOpen(true)} />
              </Tooltip>
            </div>
          </div>
        </div>
        <div className="hz-header-sub">
          <div className="hz-shell hz-header-sub-inner">
            <Segmented
              size="small"
              value={mainnet ? "mainnet" : "testnet"}
              options={[
                { label: "测试网", value: "testnet" },
                { label: "正式网", value: "mainnet" },
              ]}
              onChange={(v) => {
                const net = String(v);
                if (net === "mainnet") {
                  ask({
                    title: "看板切到正式网？",
                    content: "只换页面看哪边账户。不会停掉另一边的自动交易。启动交易才会对真金下单。",
                    okText: "确认切到正式网看板",
                    danger: true,
                    run: () => api.setNetwork("mainnet", "yes"),
                    okMsg: "已看正式网",
                  });
                } else {
                  ask({
                    title: "看板切到测试网？",
                    content: "只换页面看哪边。正式网若正在跑，不会自动停。",
                    okText: "确认切到测试网看板",
                    run: () => api.setNetwork("testnet"),
                    okMsg: "已看测试网",
                  });
                }
              }}
            />
            <div className="hz-status-line">
              <span className={"hz-dot " + (desk.ingest?.ok === false ? "is-warn" : "is-on")} />
              <span>{desk.ingest?.ok === false ? "采集异常" : "采集中"}</span>
              <span className="hz-status-sep">·</span>
              <span className={running ? "hz-status-hot" : undefined}>
                {running ? (desk.busy ? "AI 决策中" : `交易中 · ${cycleMins(desk)} 分钟/轮`) : "未交易"}
              </span>
              {!mainnet && desks.mainnet?.running ? <Tag color="red">正式网在跑</Tag> : null}
              {mainnet && desks.testnet?.running ? <Tag color="green">测试网在跑</Tag> : null}
              {desk.trader.circuit ? <Tag color="error">熔断</Tag> : null}
              {desk.trader.model ? (
                <span className="hz-status-model">
                  {desk.trader.model}
                  {effortLabel(desk.trader.reasoning_effort || desk.duty?.reasoning_effort)}
                </span>
              ) : null}
            </div>
          </div>
        </div>
      </Header>

      <Content className="hz-shell hz-content">
        {!authRequired ? (
          <Alert
            type="warning"
            showIcon
            className="hz-banner"
            message="尚未设置管理密码"
            description="本机现在可以直接进后台。部署到服务器后，你要从外网进管理台，必须在设置里加密码。游客看到的是展示页，不能改密钥、不能下单。"
            action={
              <Button size="small" onClick={() => setSettingsOpen(true)}>
                去设置
              </Button>
            }
          />
        ) : null}
        {needCfg ? (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            message="尚未完成接入"
            description="点击右上角齿轮，填写模型与币安密钥，并用测试按钮确认能对话、能读账户。配好后程序会持续采集新闻、情绪和行情。"
            action={
              <Button size="small" type="primary" onClick={() => setSettingsOpen(true)}>
                打开设置
              </Button>
            }
          />
        ) : null}
        {desk.trader.circuit ? (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            message="熔断中：暂停新开仓"
            description={`${desk.trader.circuit_reason || "亏损或回撤偏大"}。已有仓可平或改止盈止损。`}
          />
        ) : null}
        {desk.trader.safe_mode ? (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            message="模型连续失败（安全模式）"
            description="最近三轮模型报错。采集还在。安全模式只提示，不拦开仓；熔断才会暂停新开仓。请看密钥或稍后再启动。"
          />
        ) : null}
        {desk.trader.last_error && !desk.busy ? (
          <Alert type="error" showIcon closable style={{ marginBottom: 16 }} message={desk.trader.last_error} />
        ) : null}
        {desk.feed_error ? (
          <Alert type="warning" showIcon style={{ marginBottom: 16 }} message={`账户同步：${desk.feed_error}`} />
        ) : null}
        {protectNote(desk) ? (
          <Alert type="info" showIcon style={{ marginBottom: 16 }} message={protectNote(desk) || ""} description={desk.protect?.scout?.why || "有持仓时每 20 秒检查浮盈回吐，不等例行决策。"} />
        ) : null}
        {desk.trader.stop_reason ? (
          <Alert type="success" showIcon style={{ marginBottom: 16 }} message="已达权益目标" description={desk.trader.stop_reason} />
        ) : null}
        {err ? <Alert type="error" showIcon style={{ marginBottom: 16 }} message={err} /> : null}

        <div className="hz-stats">
          <div className="hz-stat" onClick={() => setTab("fills")} style={{ cursor: "pointer" }}>
            <div className="lab">
              账户权益
              {desk.trader.equity_target ? ` / 目标 ${Number(desk.trader.equity_target).toFixed(0)}` : ""}
            </div>
            <div className="val">{Number(acc.equity || 0).toFixed(2)}</div>
          </div>
          <div className="hz-stat">
            <div className="lab">今日盈亏</div>
            <div className={"val " + (acc.day_pnl != null && acc.day_pnl < 0 ? "pnl-down" : "pnl-up")}>
              {acc.day_pnl != null && acc.day_pnl >= 0 ? "+" : ""}
              {Number(acc.day_pnl ?? 0).toFixed(2)}
            </div>
          </div>
          <div className="hz-stat">
            <div className="lab">相对开跑</div>
            <div className={"val " + ((acc.return_pct ?? 0) < 0 ? "pnl-down" : "pnl-up")}>
              {((acc.return_pct ?? 0) * 100).toFixed(2)}%
            </div>
          </div>
          <div className="hz-stat">
            <div className="lab">回撤</div>
            <div className={"val " + ((acc.drawdown ?? 0) >= 0.08 ? "pnl-down" : "")}>
              {acc.drawdown != null ? ((acc.drawdown ?? 0) * 100).toFixed(2) + "%" : "—"}
            </div>
          </div>
          <div className="hz-stat" onClick={() => setTab("reviews")} style={{ cursor: "pointer" }}>
            <div className="lab">胜率</div>
            <div className="val">{fmtPct(desk.stats?.win_rate)}</div>
          </div>
          <div className="hz-stat">
            <div className="lab">可用保证金</div>
            <div className="val">{Number(acc.cash || 0).toFixed(2)}</div>
          </div>
          {Number(acc.alloc_usdt || 0) > 0 ? (
            <div className="hz-stat">
              <div className="lab">AI 额度 / 已用</div>
              <div className="val">
                {Number(acc.working_equity || 0).toFixed(0)} / {Number(acc.alloc_usdt).toFixed(0)}
              </div>
            </div>
          ) : null}
          <div className="hz-stat" onClick={() => setTab("events")} style={{ cursor: "pointer" }}>
            <div className="lab">下一轮例行</div>
            <div className="val">
              {running
                ? desk.busy
                  ? "决策中"
                  : fmtNextCycle(desk.trader.next_cycle_at)
                : "未启动"}
            </div>
          </div>
        </div>

        <Row gutter={[16, 16]} className="hz-pair">
          <Col xs={24} lg={10} className="hz-pair-col">
            <Card
              className="hz-fill-card"
              title="AI 结论"
              extra={
                <Space size={8} wrap className="hz-card-extra">
                  {running ? <Tag color="green">{desk.busy ? "模型判断中" : "自动交易"}</Tag> : <Tag>等待启动</Tag>}
                  <Button type="link" size="small" onClick={() => openPredict(true)}>
                    预测
                  </Button>
                  {desk.latest_decision ? (
                    <Button type="link" size="small" onClick={() => openDecision(desk.latest_decision)}>
                      详情
                    </Button>
                  ) : null}
                </Space>
              }
            >
              <AiConclusion
                running={running}
                busy={!!desk.busy}
                decision={desk.latest_decision}
                runningSince={desk.trader.running_since}
                onOpen={() => desk.latest_decision && openDecision(desk.latest_decision)}
                onStart={() =>
                  ask({
                    title: "启动交易？",
                    content: startTradingCopy(desk, mainnet),
                    okText: "确认启动交易",
                    danger: mainnet,
                    run: () => api.start(),
                    okMsg: "交易已启动",
                  })
                }
                onPredict={() => openPredict(true)}
              />
            </Card>
          </Col>
          <Col xs={24} lg={14} className="hz-pair-col">
            <Card className="hz-fill-card" title="当前持仓">
              {desk.positions?.length ? (
                <Table
                  rowKey="symbol"
                  size="small"
                  pagination={false}
                  onRow={(record) => ({ onClick: () => setPos(record), className: "click-row" })}
                  dataSource={desk.positions}
                  columns={positionColumns()}
                />
              ) : (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="空仓" />
              )}
            </Card>
          </Col>
        </Row>

        <LiveCollect live={desk.live} onOpen={setCoin} />

        <Card title="权益 vs BTC 买入持有" style={{ marginBottom: 16 }} styles={{ body: { height: 220 } }}>
          {curve.length < 2 ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="采集到账户权益后会画出曲线" />
          ) : (
            <ResponsiveContainer>
              <AreaChart data={curve}>
                <CartesianGrid stroke="#f0f0f0" />
                <XAxis dataKey="t" tick={{ fill: "#86909c", fontSize: 12 }} />
                <YAxis tick={{ fill: "#86909c", fontSize: 12 }} domain={["auto", "auto"]} />
                <RTooltip />
                <Area type="monotone" dataKey="aibi" name={BRAND.name} stroke="#139e8a" fill="#e6f7f3" />
                <Area type="monotone" dataKey="btc" name="BTC 持有" stroke="#c0c4cc" fill="transparent" />
              </AreaChart>
            </ResponsiveContainer>
          )}
        </Card>

        <Card>
          <Tabs
            activeKey={tab}
            onChange={setTab}
            tabBarExtraContent={
              <Button
                size="small"
                onClick={() =>
                  ask({
                    title: "生成会话复盘？",
                    content: "会根据已有决策和成交写一篇复盘，并可能写入长期记忆。",
                    okText: "生成",
                    run: () => api.sessionReview(),
                    okMsg: "已生成会话复盘",
                  })
                }
              >
                生成会话复盘
              </Button>
            }
            items={[
              {
                key: "decisions",
                label: "决策",
                children: (
                  <DecisionList
                    rows={((extra.decisions as Decision[]) || []).filter((d) => !d.failed)}
                    onOpen={openDecision}
                  />
                ),
              },
              { key: "fills", label: "成交", children: <FillTable rows={(extra.fills as FillRow[]) || []} /> },
              {
                key: "reviews",
                label: "复盘",
                children: (
                  <>
                    <AttrPanel stats={desk.stats} />
                    <ReviewList
                      rows={(extra.reviews as ReviewRow[]) || []}
                      onOpen={setReview}
                      onMake={() =>
                        ask({
                          title: "生成会话复盘？",
                          content: "会根据已有决策和成交写一篇复盘，并可能写入长期记忆。",
                          okText: "生成",
                          run: () => api.sessionReview(),
                          okMsg: "已生成会话复盘",
                        })
                      }
                    />
                  </>
                ),
              },
              {
                key: "memory",
                label: "记忆",
                children: (
                  <MemoryList
                    rows={(extra.memories as any[]) || []}
                    onChange={() => loadTab("memory")}
                  />
                ),
              },
              {
                key: "events",
                label: "值班",
                children: <EventTable rows={(extra.events as AppEventRow[]) || []} />,
              },
            ]}
          />
        </Card>
      </Content>

      <SettingsDrawer
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        onSaved={() => {
          setSettingsOpen(false);
          refresh();
        }}
        onOpenData={() => {
          setSettingsOpen(false);
          setDataOpen(true);
        }}
      />
      <DataModal open={dataOpen} onClose={() => setDataOpen(false)} />
      <CoinDrawer symbol={coin} onClose={() => setCoin(null)} />

      <Drawer title={pos?.symbol || "持仓"} open={!!pos} onClose={() => setPos(null)} extra={pos ? (
        <Button
          danger
          onClick={() =>
            ask({
              title: `平掉 ${pos.symbol}？`,
              content: "将按市价平掉这一笔，不影响其他仓位。",
              okText: "确认平仓",
              danger: true,
              run: async () => {
                await api.closeSymbol(pos.symbol);
                setPos(null);
              },
              okMsg: "已平仓",
            })
          }
        >
          平仓
        </Button>
      ) : null}>
        {pos ? (
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="方向">{pos.side === "long" ? "多" : "空"}</Descriptions.Item>
            <Descriptions.Item label="数量">{pos.qty}</Descriptions.Item>
            <Descriptions.Item label="入场">{pos.entry}</Descriptions.Item>
            <Descriptions.Item label="标记">{pos.mark}</Descriptions.Item>
            <Descriptions.Item label="杠杆">{pos.leverage}x</Descriptions.Item>
            <Descriptions.Item label="浮盈">{pos.upnl}</Descriptions.Item>
            <Descriptions.Item label="止损">{pos.stop_loss ?? "—"}</Descriptions.Item>
            <Descriptions.Item label="止盈">{pos.take_profit ?? "—"}</Descriptions.Item>
            <Descriptions.Item label="保护">{protectLabels(pos)}</Descriptions.Item>
            <Descriptions.Item label="清算价">{pos.liq_price ? Number(pos.liq_price).toPrecision(6) : "—"}</Descriptions.Item>
            <Descriptions.Item label="距爆仓">
              {pos.liq_dist_pct == null ? "—" : `${(pos.liq_dist_pct * 100).toFixed(2)}%`}
              {pos.protect === "no_sl" ? " · 交易所止损单缺失" : ""}
            </Descriptions.Item>
            <Descriptions.Item label="论点">{pos.thesis || "—"}</Descriptions.Item>
            <Descriptions.Item label="空方">{pos.bear_case || "—"}</Descriptions.Item>
          </Descriptions>
        ) : null}
      </Drawer>

      <Modal
        title={decision ? `第 ${decision.cycle} 轮${decisionKindLabel(decision)}${fmtWhen(decision.ts) ? ` · ${fmtWhen(decision.ts)}` : ""}` : "决策"}
        open={!!decision}
        onCancel={() => setDecision(null)}
        width={880}
        footer={<Button onClick={() => setDecision(null)}>关闭</Button>}
      >
        {decision ? (
          <DecisionDetail decision={decision} showMaterials materialsLoading={decision.user_prompt == null} />
        ) : null}
      </Modal>

      <Modal title={review?.title} open={!!review} onCancel={() => setReview(null)} footer={<Button onClick={() => setReview(null)}>关闭</Button>} width={640}>
        {review ? <pre className="mono">{review.body}</pre> : null}
      </Modal>

      <Modal
        title="AI 预测"
        open={predictOpen}
        onCancel={() => setPredictOpen(false)}
        width={880}
        footer={
          <Space>
            <Button onClick={() => openPredict(true)} loading={predictBusy}>
              再预测一次
            </Button>
            <Button type="primary" onClick={() => setPredictOpen(false)}>
              关闭
            </Button>
          </Space>
        }
      >
        <Typography.Paragraph type="secondary" style={{ marginTop: 0 }}>
          同一模型、同一套提示词。过风控后只显示会怎么做，不会向交易所下单。
        </Typography.Paragraph>
        {predictBusy ? (
          <div style={{ display: "grid", placeItems: "center", padding: "24px 0" }}>
            <Spin tip="正在根据当前盘面预测" />
          </div>
        ) : null}
        {predictErr ? <Alert type="warning" showIcon style={{ marginBottom: 12 }} message={predictErr} /> : null}
        {predictView ? (
          <div>
            <Typography.Text type="secondary">
              第 {predictView.cycle} 轮
              {fmtWhen(predictView.ts) ? ` · ${fmtWhen(predictView.ts)}` : ""}
              {predictView.latency_ms ? ` · ${predictView.latency_ms}ms` : ""}
              {predictBusy ? " · 正在更新" : ""}
            </Typography.Text>
            <DecisionDetail decision={predictView} />
          </div>
        ) : !predictBusy ? (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有预测结果" />
        ) : null}
      </Modal>
    </Layout>
  );
}

function effortLabel(raw: string | undefined) {
  if (!raw) return "";
  const map: Record<string, string> = { low: "低", medium: "中", high: "高", xhigh: "极高" };
  const t = map[raw] || raw;
  return ` · ${t}`;
}

function pnlClass(v: number | null | undefined) {
  if (v == null) return "";
  return v >= 0 ? "pnl-up" : "pnl-down";
}

function positionColumns() {
  return [
    { title: "品种", dataIndex: "symbol" },
    {
      title: "方向",
      dataIndex: "side",
      width: 72,
      render: (s: string) => <Tag color={s === "long" ? "green" : "red"}>{s === "long" ? "多" : "空"}</Tag>,
    },
    { title: "杠杆", dataIndex: "leverage", width: 64, render: (v: number) => `${v}x` },
    {
      title: "浮盈",
      dataIndex: "upnl",
      render: (v: number) => <span className={pnlClass(v)}>{Number(v).toFixed(2)}</span>,
    },
    { title: "止损", dataIndex: "stop_loss", render: (v: number | null) => (v ? Number(v) : "—") },
    { title: "止盈", dataIndex: "take_profit", render: (v: number | null) => v ?? "—" },
    {
      title: "保护",
      key: "protect",
      width: 168,
      render: (_: unknown, row: PositionRow) => protectLabels(row),
    },
    {
      title: "距爆仓",
      dataIndex: "liq_dist_pct",
      width: 88,
      render: (v: number | null) => {
        if (v == null) return "—";
        return <span className={v <= 0.04 ? "pnl-down" : ""}>{(v * 100).toFixed(1)}%</span>;
      },
    },
  ];
}

function AttrPanel({ stats }: { stats: Desk["stats"] }) {
  if (!stats?.n) {
    return (
      <Typography.Paragraph type="secondary" style={{ marginBottom: 12 }}>
        平仓后这里会给出胜率、平均 R、手续费和按币 / 出场拆分。
      </Typography.Paragraph>
    );
  }
  return (
    <div style={{ marginBottom: 16 }}>
      <Space size={24} wrap style={{ marginBottom: 10 }}>
        <Typography.Text>
          胜率 <b>{fmtPct(stats.win_rate)}</b>
        </Typography.Text>
        <Typography.Text>
          平均 R <b>{stats.avg_r == null ? "—" : Number(stats.avg_r).toFixed(2)}</b>
        </Typography.Text>
        <Typography.Text>
          手续费 <b>{Number(stats.fees || 0).toFixed(2)}</b>
        </Typography.Text>
        <Typography.Text>
          已实现 <b className={pnlClass(stats.pnl)}>{Number(stats.pnl || 0).toFixed(2)}</b>
        </Typography.Text>
        <Typography.Text type="secondary">{stats.n} 笔</Typography.Text>
      </Space>
      <Row gutter={16}>
        <Col xs={24} md={12}>
          <Table
            size="small"
            pagination={false}
            rowKey="symbol"
            dataSource={stats.by_symbol}
            columns={[
              { title: "品种", dataIndex: "symbol" },
              { title: "笔", dataIndex: "n", width: 48 },
              { title: "胜率", dataIndex: "win_rate", render: (v: number | null) => fmtPct(v) },
              {
                title: "盈亏",
                dataIndex: "pnl",
                render: (v: number) => <span className={pnlClass(v)}>{Number(v).toFixed(2)}</span>,
              },
            ]}
          />
        </Col>
        <Col xs={24} md={12}>
          <Table
            size="small"
            pagination={false}
            rowKey="reason"
            dataSource={stats.by_exit}
            columns={[
              { title: "出场", dataIndex: "reason", render: (v: string) => exitLabel(v) },
              { title: "笔", dataIndex: "n", width: 48 },
              {
                title: "盈亏",
                dataIndex: "pnl",
                render: (v: number) => <span className={pnlClass(v)}>{Number(v).toFixed(2)}</span>,
              },
            ]}
          />
        </Col>
      </Row>
    </div>
  );
}

function protectNote(desk: Desk): string | null {
  const p = desk.protect;
  if (!p?.last_at) return null;
  const t = Date.parse(p.last_at);
  if (!Number.isFinite(t) || Date.now() - t > 180000) return null;
  const closed = p.closed || [];
  const locked = p.locked || [];
  if (closed.length) return `仓内保护已回吐平仓 ${closed.join(" ")}`;
  if (locked.length) return `仓内保护已把止损提到保本 ${locked.map((x) => x.symbol).join(" ")}`;
  if (p.wake) return "仓内侦察已叫醒主模型";
  return null;
}

function fmtPct(v: number | null | undefined) {
  if (v == null) return "—";
  return `${(v * 100).toFixed(0)}%`;
}

function fmtWhen(iso: string | null | undefined) {
  if (!iso) return "";
  const d = new Date(iso);
  if (!d.getTime()) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  const clock = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const today = new Date();
  if (d.toDateString() === today.toDateString()) return clock;
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${clock}`;
}

function exitLabel(v: string) {
  const map: Record<string, string> = {
    stop_loss: "止损",
    take_profit: "止盈",
    giveback: "回吐",
    model_close: "模型平",
    target: "目标",
    model_open: "开仓",
    model_add: "加仓",
    model_reverse: "反向",
    manual_close: "手动平",
    panic: "全平",
    liquidation: "强平",
    sl_abort: "止损失败撤仓",
    reconcile: "对账平",
  };
  return map[v] || v;
}

function cycleMins(desk?: Desk | null) {
  const n = Number(desk?.trader?.cycle_minutes);
  if (!Number.isFinite(n) || n <= 0) return 10;
  return Math.max(1, Math.min(60, Math.round(n)));
}

function fmtNextCycle(iso: string | null | undefined) {
  if (!iso) return "马上";
  const d = new Date(iso);
  if (!d.getTime()) return "马上";
  if (d.getTime() - Date.now() <= 15000) return "马上";
  return fmtWhen(iso) || "马上";
}

function startTradingCopy(desk: Desk | null, mainnet: boolean) {
  const head = `采集不会停。启动后立刻决策一轮，之后约每 ${cycleMins(desk)} 分钟一轮，有新闻或异动会提前叫醒。`;
  return mainnet ? `${head}将对正式网真实账户下单。` : `${head}模型根据已入库新闻和因子开仓。`;
}

function decisionKindTag(d?: Decision | null) {
  const k = decisionKindText(d);
  return <Tag color={k.color}>{k.text}</Tag>;
}

function protectLabels(row: PositionRow) {
  const slHung = Boolean(row.sl_order_id) || (row.protect === "ok" && Boolean(row.stop_loss));
  const tpHung = Boolean(row.tp_order_id);
  return (
    <Space size={4} wrap>
      {row.protect === "bare" || !row.stop_loss ? (
        <Tag>无止损</Tag>
      ) : slHung ? (
        <Tag color="green">止损已挂</Tag>
      ) : (
        <Tag color="red">止损未挂</Tag>
      )}
      {!row.take_profit ? (
        <Tag>无止盈</Tag>
      ) : tpHung ? (
        <Tag color="green">止盈已挂</Tag>
      ) : (
        <Tag color="orange">止盈未挂</Tag>
      )}
    </Space>
  );
}

function fillAction(row: FillRow) {
  if (row.reason === "model_add") return "加仓";
  if (row.action === "open") return "开仓";
  if (row.action === "close") return "平仓";
  return row.action || "—";
}

function fmtPx(v: number | null | undefined) {
  const n = Number(v);
  if (!n) return "—";
  if (n >= 1000) return n.toFixed(2);
  if (n >= 1) return n.toFixed(4);
  return Number(n.toPrecision(6)).toString();
}

function isBeforeStart(decision: Decision | null, runningSince?: string | null) {
  if (!decision?.ts || !runningSince) return false;
  const a = new Date(decision.ts).getTime();
  const b = new Date(runningSince).getTime();
  return !!(a && b && a < b);
}

function AiConclusion({
  running,
  busy,
  decision,
  runningSince,
  onOpen,
  onStart,
  onPredict,
}: {
  running: boolean;
  busy: boolean;
  decision: Decision | null;
  runningSince?: string | null;
  onOpen: () => void;
  onStart: () => void;
  onPredict: () => void;
}) {
  const stale = running && isBeforeStart(decision, runningSince);
  if (stale || (busy && !decision)) {
    return (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="第一轮判断中，模型还在想，大约一两分钟"
      />
    );
  }
  if (decision) {
    return <Thought decision={decision} onOpen={onOpen} />;
  }
  if (running) {
    return (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="交易已启动，等待第一份结论" />
    );
  }
  return (
    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="采集在下方持续入库。启动交易会真下单；点预测只看当前观点。">
      <Space>
        <Button type="primary" onClick={onStart}>
          启动交易
        </Button>
        <Button icon={<EyeOutlined />} onClick={onPredict}>
          预测
        </Button>
      </Space>
    </Empty>
  );
}

function Thought({ decision, onOpen }: { decision: Decision | null; onOpen: () => void }) {
  if (!decision) {
    return (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有结论" />
    );
  }
  return (
    <div className="thought-scroll" onClick={onOpen} style={{ cursor: "pointer" }}>
      <Typography.Text type="secondary">
        第 {decision.cycle} 轮{decisionKindLabel(decision)}
        {fmtWhen(decision.ts) ? ` · ${fmtWhen(decision.ts)}` : ""} · 点击看全文
      </Typography.Text>
      <div style={{ margin: "8px 0" }}>
        {decisionKindTag(decision)}
        {(decision.accepted || []).length ? (
          (decision.accepted || []).map((a, i) => (
            <Tag key={"c" + i} color={isPredictDecision(decision) ? "blue" : "green"} style={{ marginBottom: 6 }}>
              {actionOutcomePrefix(decision, a)} {actionLabel(a)}
            </Tag>
          ))
        ) : (
          <Tag>{emptyDecisionText(decision)}</Tag>
        )}
      </div>
      <Typography.Paragraph className="hz-thought hz-thought-clamp">{decision.thought || "（无 thought）"}</Typography.Paragraph>
      {(decision.accepted || []).map((a, i) => (
        <Tag key={"a" + i} color="success" style={{ marginBottom: 6 }}>通过 {a.reason}</Tag>
      ))}
      {(decision.rejected || []).map((a, i) => (
        <Tag key={"r" + i} color="warning">驳回 {a.reason}</Tag>
      ))}
    </div>
  );
}

function actionLabel(row: any) {
  const act = row?.action || row || {};
  const t = act.type;
  if (t === "open") {
    return `开${act.side === "short" ? "空" : "多"} ${act.symbol || ""} ${act.leverage || ""}x`;
  }
  if (t === "close") return `平仓 ${act.symbol || ""}`;
  if (t === "update_exits") return `改止盈止损 ${act.symbol || ""}`;
  return t || "观望";
}

function DecisionList({ rows, onOpen }: { rows: Decision[]; onOpen: (d: Decision) => void }) {
  if (!rows.length) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无结论，启动交易或预测后会出现在这里" />;
  }
  return (
    <div className="hz-tab-scroll">
      <Space direction="vertical" style={{ width: "100%" }} size={8}>
        {rows.map((d) => (
          <Card key={d.id} size="small" hoverable onClick={() => onOpen(d)}>
            <Typography.Text type="secondary">
              #{d.cycle} {decisionKindTag(d)}
              {fmtWhen(d.ts) ? ` · ${fmtWhen(d.ts)}` : ""} · 点击查看全文
            </Typography.Text>
            <div className="hz-dec-body">{d.thought}</div>
          </Card>
        ))}
      </Space>
    </div>
  );
}

function EventTable({ rows }: { rows: AppEventRow[] }) {
  return (
    <Table
      rowKey="id"
      size="small"
      dataSource={rows}
      pagination={{ pageSize: 10, hideOnSinglePage: true }}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有值班事件" /> }}
      columns={[
        { title: "时间", dataIndex: "ts", render: (v: string) => fmtWhen(v) || "—" },
        { title: "类", dataIndex: "kind", width: 88 },
        { title: "事件", dataIndex: "title" },
        { title: "说明", dataIndex: "detail", ellipsis: true },
        { title: "品种", dataIndex: "symbol", render: (v: string) => v || "—" },
      ]}
    />
  );
}

function FillTable({ rows }: { rows: FillRow[] }) {
  return (
    <Table
      rowKey="id"
      size="small"
      dataSource={rows}
      pagination={{ pageSize: 8, hideOnSinglePage: true }}
      locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无成交" /> }}
      columns={[
        { title: "时间", dataIndex: "ts", render: (v: string) => fmtWhen(v) || "—" },
        { title: "动作", render: (_: unknown, r: FillRow) => fillAction(r) },
        { title: "品种", dataIndex: "symbol" },
        {
          title: "方向",
          dataIndex: "side",
          render: (s: string) => (s === "long" ? "多" : s === "short" ? "空" : s || "—"),
        },
        { title: "价格", dataIndex: "price", render: (v: number) => fmtPx(v) },
        { title: "数量", dataIndex: "qty", render: (v: number) => fmtPx(v) },
        { title: "手续费", dataIndex: "fee", render: (v: number) => (v == null || Number.isNaN(Number(v)) ? "—" : Number(v).toFixed(4)) },
        { title: "原因", dataIndex: "reason", render: (v: string) => exitLabel(v) },
        { title: "订单号", dataIndex: "order_id", render: (v: string) => v || "—" },
      ]}
    />
  );
}

function ReviewList({ rows, onOpen, onMake }: { rows: ReviewRow[]; onOpen: (r: ReviewRow) => void; onMake: () => void }) {
  if (!rows.length) {
    return (
      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有复盘">
        <Button onClick={onMake}>生成会话复盘</Button>
      </Empty>
    );
  }
  return (
    <div className="hz-tab-scroll">
      <Space direction="vertical" style={{ width: "100%" }}>
        {rows.map((r) => (
          <Card key={r.id} size="small" hoverable title={`${r.grade || ""} ${r.title}`} onClick={() => onOpen(r)}>
            <Typography.Paragraph ellipsis={{ rows: 3 }}>{r.body}</Typography.Paragraph>
          </Card>
        ))}
      </Space>
    </div>
  );
}


