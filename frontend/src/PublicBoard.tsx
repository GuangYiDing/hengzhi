/** 游客展示页：权益、持仓、决策，不能改配置也不能下单。 */
import { useEffect, useMemo, useState } from "react";
import {
  Alert,
  Button,
  Card,
  Col,
  Empty,
  Layout,
  Modal,
  Row,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import DecisionDetail from "./components/DecisionDetail";
import { api } from "./api";
import { BRAND } from "./brand";
import type { Decision, FillRow, ReviewRow } from "./types";
import { actionOutcomePrefix, decisionKindText, emptyDecisionText, isPredictDecision } from "./decisionStatus";
import { useVisiblePoll } from "./useVisiblePoll";

const { Header, Content } = Layout;

type Board = {
  trader: {
    model: string;
    network: string;
    running: boolean;
    predicting?: boolean;
    cycle_count: number;
    last_cycle_at: string | null;
    cycle_minutes?: number;
    next_cycle_at?: string | null;
    circuit?: boolean;
    circuit_reason?: string | null;
    safe_mode?: boolean;
  };
  account: {
    equity: number;
    unrealized: number;
    cash: number;
    day_pnl: number | null;
    return_pct: number | null;
    drawdown?: number | null;
  };
  positions: {
    symbol: string;
    side: string;
    qty: number;
    entry: number;
    mark: number;
    leverage: number;
    upnl: number;
    stop_loss?: number | null;
    take_profit?: number | null;
    thesis?: string | null;
  }[];
  stats?: {
    n: number;
    win_rate: number | null;
    pnl: number;
    fees: number;
    avg_r: number | null;
  };
  equity_curve: { t: string; equity: number; btc_mark: number | null }[];
  latest_decision: Decision | null;
  decisions: Decision[];
  recent_fills: FillRow[];
  recent_reviews: ReviewRow[];
  busy: boolean;
};

export default function PublicBoard({ preview = false }: { preview?: boolean }) {
  const [board, setBoard] = useState<Board | null>(null);
  const [err, setErr] = useState("");
  const [tab, setTab] = useState("decisions");
  const [decision, setDecision] = useState<Decision | null>(null);
  const [review, setReview] = useState<ReviewRow | null>(null);
  const [meOwner, setMeOwner] = useState(false);

  useEffect(() => {
    api.me().then((m) => setMeOwner(m.role === "owner")).catch(() => setMeOwner(false));
  }, []);

  useVisiblePoll(async () => {
    try {
      const d = await api.publicBoard();
      setBoard(d);
      setErr("");
    } catch (e: any) {
      setErr(String(e.message || e));
    }
  }, 8000);

  const curve = useMemo(() => {
    if (!board) return [];
    const arr = board.equity_curve || [];
    const b0 = arr.find((x) => x.btc_mark)?.btc_mark;
    const e0 = arr[0]?.equity || board.account.equity || 0;
    return arr.map((p) => ({
      t: (p.t || "").slice(11, 16),
      aibi: p.equity,
      btc: b0 && p.btc_mark ? e0 * (p.btc_mark / b0) : null,
    }));
  }, [board]);

  if (!board) {
    return (
      <div style={{ display: "grid", placeItems: "center", height: "100vh" }}>
        <Spin size="large" tip="加载展示" />
      </div>
    );
  }

  const acc = board.account;
  const running = board.trader.running;
  const predicting = !!board.trader.predicting && !running;
  const mainnet = board.trader.network === "mainnet";

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Header className="hz-header">
        <div className="hz-shell hz-header-bar">
          <div className="hz-brand">
            <img className="brand-logo" src={BRAND.logo} alt={BRAND.name} />
            <div className="aibi-header-title">
              <div className="name">{BRAND.name}</div>
              <div className="sub">{BRAND.slogan} · 公开展示</div>
            </div>
          </div>
          <div className="hz-header-actions">
            {preview || meOwner ? (
              <Button type="primary" href="/desk">
                返回管理台
              </Button>
            ) : (
              <Button href="/desk">管理台</Button>
            )}
          </div>
        </div>
        <div className="hz-header-sub">
          <div className="hz-shell hz-header-sub-inner">
            <div className="hz-status-line">
              <Tag color={mainnet ? "red" : "default"}>{mainnet ? "正式网" : "测试网"}</Tag>
              <span className={"hz-dot " + (running || predicting ? "is-on" : "")} />
              <span className={running || predicting ? "hz-status-hot" : undefined}>
                {running
                  ? board.busy
                    ? "AI 决策中"
                    : `交易中 · ${Math.max(1, Number(board.trader.cycle_minutes) || 1)} 分钟/轮`
                  : predicting
                    ? board.busy
                      ? "AI 预测中"
                      : "仅预测"
                    : "未自动交易"}
              </span>
              {board.trader.circuit ? <Tag color="error">熔断</Tag> : null}
              {board.trader.model ? <span className="hz-status-model">{board.trader.model}</span> : null}
            </div>
          </div>
        </div>
      </Header>

      <Content className="hz-shell hz-content">
        {preview || meOwner ? (
          <Alert
            type="info"
            showIcon
            className="hz-banner"
            message="这是游客看到的页面。配置、启停、平仓都在管理台，需要密码。"
          />
        ) : null}
        {board.trader.circuit ? (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            message="熔断中：暂停新开仓"
            description={board.trader.circuit_reason || ""}
          />
        ) : null}
        {board.trader.safe_mode ? (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            message="模型连续失败"
            description="最近三轮模型报错。安全模式只提示，不拦开仓。"
          />
        ) : null}
        {predicting ? (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            message="当前仅预测，模型给出观点但不下单。"
          />
        ) : null}
        {err ? <Alert type="error" showIcon style={{ marginBottom: 16 }} message={err} /> : null}

        <div className="hz-public-hero">
          <Typography.Title level={3} style={{ marginTop: 0, marginBottom: 8 }}>
            实盘决策公开跟踪
          </Typography.Title>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            只读展示权益、持仓和模型结论。不构成投资建议，过往表现不代表未来收益。
          </Typography.Paragraph>
        </div>

        <div className="hz-stats">
          <div className="hz-stat">
            <div className="lab">权益</div>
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
          <div className="hz-stat">
            <div className="lab">胜率</div>
            <div className="val">{fmtPct(board.stats?.win_rate)}</div>
          </div>
          <div className="hz-stat">
            <div className="lab">已实现</div>
            <div className={"val " + ((board.stats?.pnl ?? 0) < 0 ? "pnl-down" : "pnl-up")}>
              {Number(board.stats?.pnl ?? 0).toFixed(2)}
            </div>
          </div>
        </div>

        <Row gutter={[16, 16]} className="hz-pair">
          <Col xs={24} lg={10} className="hz-pair-col">
            <Card
              className="hz-fill-card"
              title="最新结论"
              extra={
                board.latest_decision ? (
                  <Button type="link" size="small" onClick={() => setDecision(board.latest_decision)}>
                    详情
                  </Button>
                ) : null
              }
            >
              {board.latest_decision ? (
                <div className="thought-scroll" style={{ cursor: "pointer" }} onClick={() => setDecision(board.latest_decision)}>
                  <Typography.Text type="secondary">
                    第 {board.latest_decision.cycle} 轮{board.latest_decision.kind === "predict" ? "预测" : "决策"}
                    {fmtWhen(board.latest_decision.ts) ? ` · ${fmtWhen(board.latest_decision.ts)}` : ""}
                  </Typography.Text>
                  <div style={{ margin: "8px 0" }}>
                    <Tag color={decisionKindText(board.latest_decision).color}>
                      {decisionKindText(board.latest_decision).text}
                    </Tag>
                    {(board.latest_decision.accepted || []).length ? (
                      (board.latest_decision.accepted || []).map((a, i) => (
                        <Tag key={i} color={isPredictDecision(board.latest_decision) ? "blue" : "green"}>
                          {actionOutcomePrefix(board.latest_decision, a)} {actionLabel(a)}
                        </Tag>
                      ))
                    ) : (
                      <Tag>{emptyDecisionText(board.latest_decision)}</Tag>
                    )}
                  </div>
                  <Typography.Paragraph>{board.latest_decision.thought || "（无 thought）"}</Typography.Paragraph>
                </div>
              ) : (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有决策" />
              )}
            </Card>
          </Col>
          <Col xs={24} lg={14} className="hz-pair-col">
            <Card className="hz-fill-card" title="当前持仓">
              {board.positions?.length ? (
                <Table
                  rowKey="symbol"
                  size="small"
                  pagination={false}
                  dataSource={board.positions}
                  columns={[
                    { title: "品种", dataIndex: "symbol" },
                    {
                      title: "方向",
                      dataIndex: "side",
                      width: 64,
                      render: (s: string) => (
                        <Tag color={s === "long" ? "green" : "red"}>{s === "long" ? "多" : "空"}</Tag>
                      ),
                    },
                    { title: "杠杆", dataIndex: "leverage", width: 64, render: (v: number) => `${v}x` },
                    {
                      title: "浮盈",
                      dataIndex: "upnl",
                      render: (v: number) => <span className={v >= 0 ? "pnl-up" : "pnl-down"}>{Number(v).toFixed(2)}</span>,
                    },
                    { title: "论点", dataIndex: "thesis", ellipsis: true, render: (v: string) => v || "—" },
                  ]}
                />
              ) : (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="空仓" />
              )}
            </Card>
          </Col>
        </Row>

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
            items={[
              {
                key: "decisions",
                label: "决策",
                children: (
                  <div className="hz-tab-scroll">
                    {board.decisions?.length ? (
                      <Space direction="vertical" style={{ width: "100%" }} size={8}>
                        {board.decisions.map((d) => (
                          <Card key={d.id} size="small" hoverable onClick={() => setDecision(d)}>
                            <Typography.Text type="secondary">
                              #{d.cycle} <Tag color={decisionKindText(d).color}>{decisionKindText(d).text}</Tag>
                              {fmtWhen(d.ts) ? ` · ${fmtWhen(d.ts)}` : ""}
                            </Typography.Text>
                            <div className="hz-dec-body">{d.thought}</div>
                          </Card>
                        ))}
                      </Space>
                    ) : (
                      <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无决策" />
                    )}
                  </div>
                ),
              },
              {
                key: "fills",
                label: "成交",
                children: (
                  <Table
                    rowKey="id"
                    size="small"
                    dataSource={board.recent_fills}
                    pagination={{ pageSize: 8, hideOnSinglePage: true }}
                    locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无成交" /> }}
                    columns={[
                      { title: "时间", dataIndex: "ts", render: (v: string) => fmtWhen(v) || "—" },
                      {
                        title: "动作",
                        render: (_: unknown, r: FillRow) =>
                          r.reason === "model_add" ? "加仓" : r.action === "close" ? "平仓" : "开仓",
                      },
                      { title: "品种", dataIndex: "symbol" },
                      {
                        title: "方向",
                        dataIndex: "side",
                        render: (s: string) => (s === "long" ? "多" : s === "short" ? "空" : s || "—"),
                      },
                      {
                        title: "价格",
                        dataIndex: "price",
                        render: (v: number) => {
                          const n = Number(v);
                          if (!n) return "—";
                          return n >= 1000 ? n.toFixed(2) : n >= 1 ? n.toFixed(4) : String(Number(n.toPrecision(6)));
                        },
                      },
                      { title: "原因", dataIndex: "reason", render: (v: string) => v?.replace("model_open", "开仓").replace("model_add", "加仓").replace("model_close", "模型平").replace("giveback", "回吐") || "—" },
                    ]}
                  />
                ),
              },
              {
                key: "reviews",
                label: "复盘",
                children: board.recent_reviews?.length ? (
                  <div className="hz-tab-scroll">
                    <Space direction="vertical" style={{ width: "100%" }} size={8}>
                      {board.recent_reviews.map((r) => (
                        <Card key={r.id} size="small" hoverable onClick={() => setReview(r)}>
                          <Space>
                            {r.grade ? <Tag>{r.grade}</Tag> : null}
                            <Typography.Text>{r.title}</Typography.Text>
                          </Space>
                        </Card>
                      ))}
                    </Space>
                  </div>
                ) : (
                  <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="还没有复盘" />
                ),
              },
            ]}
          />
        </Card>

        <Typography.Paragraph type="secondary" style={{ marginTop: 24, textAlign: "center" }}>
          {BRAND.name} 自动交易展示 · 不提供跟单 · 密钥与启停不对游客开放
        </Typography.Paragraph>
      </Content>

      <Modal
        title={decision ? `第 ${decision.cycle} 轮${decision.kind === "predict" ? "预测" : "决策"}${fmtWhen(decision.ts) ? ` · ${fmtWhen(decision.ts)}` : ""}` : "决策"}
        open={!!decision}
        onCancel={() => setDecision(null)}
        footer={<Button onClick={() => setDecision(null)}>关闭</Button>}
        width={880}
      >
        {decision ? <DecisionDetail decision={decision} /> : null}
      </Modal>
      <Modal
        title={review?.title}
        open={!!review}
        onCancel={() => setReview(null)}
        footer={<Button onClick={() => setReview(null)}>关闭</Button>}
        width={640}
      >
        {review ? <pre className="mono">{review.body}</pre> : null}
      </Modal>
    </Layout>
  );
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

function actionLabel(row: any) {
  const act = row?.action || row || {};
  const t = act.type;
  if (t === "open") return `开${act.side === "short" ? "空" : "多"} ${act.symbol || ""} ${act.leverage || ""}x`;
  if (t === "close") return `平仓 ${act.symbol || ""}`;
  if (t === "update_exits") return `改止盈止损 ${act.symbol || ""}`;
  return t || "观望";
}
