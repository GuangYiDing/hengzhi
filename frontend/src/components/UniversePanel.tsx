/** 设置里的交易品种：币安名单列表 + AI 帮我选 + 自选开关。 */
import { useEffect, useMemo, useState } from "react";
import { Button, Input, Popconfirm, Segmented, Space, Switch, Table, Tag, Typography, message } from "antd";
import { api } from "../api";
import { useVisiblePoll } from "../useVisiblePoll";

const MODE_HELP: Record<string, string> = {
  locked: "AI 只能买卖你启用的品种。仍可点「AI 帮我选」看推荐，但不会自动加入。",
  recommend: "点「AI 帮我选」会根据成交额和新闻给出推荐，你确认后才交易。",
  free: "交易循环里模型可自行加币并开仓，不必等你点选。这里「AI 帮我选」仍可先看一轮推荐。",
};

function fmtVol(v: number | null | undefined) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  if (n >= 1e9) return (n / 1e9).toFixed(2) + "B";
  if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
  return n.toFixed(0);
}

function fmtChg(v: number | null | undefined) {
  if (v == null || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  return (n >= 0 ? "+" : "") + n.toFixed(2) + "%";
}

export default function UniversePanel({ active = true }: { active?: boolean }) {
  const [state, setState] = useState<any>(null);
  const [listed, setListed] = useState<any[]>([]);
  const [listedBusy, setListedBusy] = useState(false);
  const [aiBusy, setAiBusy] = useState(false);
  const [note, setNote] = useState("");
  const [kw, setKw] = useState("");

  function load() {
    api.universe().then(setState).catch((e) => message.error(String(e.message || e)));
  }

  async function loadListed(toast = false) {
    setListedBusy(true);
    try {
      const r = await api.universeListed();
      setListed(r.symbols || []);
      if (toast) message.success(`已获取 ${r.count || 0} 个 USDT 永续`);
    } catch (e: any) {
      message.error(String(e.message || e));
    } finally {
      setListedBusy(false);
    }
  }

  useVisiblePoll(() => {
    if (active) load();
  }, 8000);

  useEffect(() => {
    if (!active) return;
    load();
    loadListed(false);
  }, [active]);

  const have = useMemo(() => new Set((state?.symbols || []).map((s: any) => s.id)), [state]);
  const filtered = useMemo(() => {
    const k = kw.trim().toLowerCase();
    if (!k) return listed;
    return listed.filter((x) => String(x.id + x.name).toLowerCase().includes(k));
  }, [listed, kw]);

  if (!state) return null;
  const pending = state.pending || [];
  const rows = state.symbols || [];
  const enabled = rows.filter((r: any) => r.enabled).length;

  return (
    <div>
      <Typography.Paragraph type="secondary" style={{ marginTop: 0 }}>
        只做币安 USDT 永续，不设 12 个上限。当前启用 {enabled} 个。{MODE_HELP[state.mode] || ""}
      </Typography.Paragraph>
      <Segmented
        block
        value={state.mode}
        options={[
          { label: "仅自选", value: "locked" },
          { label: "AI 推荐，我们确认", value: "recommend" },
          { label: "允许 AI 自行加入", value: "free" },
        ]}
        onChange={async (v) => {
          try {
            setState(await api.universeMode(String(v)));
            message.success("权限已更新");
          } catch (e: any) {
            message.error(String(e.message || e));
          }
        }}
        style={{ marginBottom: 16 }}
      />

      <Space wrap style={{ marginBottom: 12 }}>
        <Button
          type="primary"
          loading={aiBusy}
          onClick={async () => {
            setAiBusy(true);
            try {
              const r = await api.universeAiPick();
              setState(r.catalog);
              setNote(r.note || "");
              message.success(`AI 推荐了 ${r.picks?.length || 0} 个币，请在上方确认`);
            } catch (e: any) {
              message.error(String(e.message || e));
            } finally {
              setAiBusy(false);
            }
          }}
        >
          AI 帮我选
        </Button>
        <Button loading={listedBusy} onClick={() => loadListed(true)}>
          {listed.length ? `刷新名单（${listed.length}）` : "获取币种名单"}
        </Button>
      </Space>
      {note ? <Typography.Paragraph>{note}</Typography.Paragraph> : null}

      {pending.length ? (
        <div style={{ marginBottom: 16 }}>
          <div className="hz-mem-bar" style={{ marginBottom: 8 }}>
            <Typography.Title level={5} style={{ margin: 0 }}>
              AI 推荐待确认
            </Typography.Title>
            <Button size="small" type="primary" onClick={async () => setState(await api.universeAcceptAll())}>
              全部采纳
            </Button>
          </div>
          {pending.map((p: any) => (
            <div key={p.id} className="hz-mem" style={{ marginBottom: 8 }}>
              <div className="hz-mem-bar">
                <div>
                  <Tag color="cyan">{p.name || p.id}</Tag>
                  <Typography.Text>{p.reason || "无理由"}</Typography.Text>
                </div>
                <Space>
                  <Button
                    size="small"
                    type="primary"
                    onClick={async () => {
                      try {
                        setState(await api.universeAccept(p.id));
                        message.success("已加入自选");
                      } catch (e: any) {
                        message.error(String(e.message || e));
                      }
                    }}
                  >
                    采纳
                  </Button>
                  <Button size="small" onClick={async () => setState(await api.universeReject(p.id))}>
                    忽略
                  </Button>
                </Space>
              </div>
            </div>
          ))}
        </div>
      ) : null}

      <Typography.Title level={5}>币安可交易名单</Typography.Title>
      <Input
        allowClear
        placeholder="搜索，如 PEPE、AVAX、BTC"
        value={kw}
        onChange={(e) => setKw(e.target.value)}
        style={{ marginBottom: 8, maxWidth: 280 }}
      />
      <Table
        rowKey="id"
        size="small"
        pagination={{ pageSize: 8, showSizeChanger: false, showTotal: (n) => `共 ${n} 个` }}
        dataSource={filtered}
        locale={{ emptyText: listedBusy ? "正在从币安拉取…" : "点上方「获取币种名单」" }}
        columns={[
          { title: "品种", dataIndex: "name", width: 90, render: (n: string, r: any) => <span>{n}<Typography.Text type="secondary"> {r.id}</Typography.Text></span> },
          {
            title: "24h",
            dataIndex: "chg",
            width: 88,
            render: (v: number) => <span className={v >= 0 ? "pnl-up" : "pnl-down"}>{fmtChg(v)}</span>,
          },
          { title: "成交额", dataIndex: "quote_vol", width: 88, render: (v: number) => fmtVol(v) },
          {
            title: "",
            width: 88,
            render: (_: unknown, r: any) =>
              have.has(r.id) ? (
                <Typography.Text type="secondary">已选</Typography.Text>
              ) : (
                <Button size="small" onClick={async () => setState(await api.universeAdd(r.id))}>
                  加入
                </Button>
              ),
          },
        ]}
      />

      <Typography.Title level={5} style={{ marginTop: 20 }}>
        已选品种
      </Typography.Title>
      <Table
        rowKey="id"
        size="small"
        pagination={false}
        dataSource={rows}
        columns={[
          { title: "品种", dataIndex: "id", width: 120 },
          {
            title: "来源",
            dataIndex: "source",
            width: 80,
            render: (s: string, r: any) => (r.builtin || s === "builtin" ? "内置" : s === "ai" ? "AI" : "自选"),
          },
          { title: "说明", dataIndex: "reason", ellipsis: true, render: (v: string) => v || "—" },
          {
            title: "启用",
            width: 80,
            render: (_: unknown, r: any) => (
              <Switch checked={!!r.enabled} onChange={async (v) => setState(await api.universeToggle(r.id, v))} />
            ),
          },
          {
            title: "",
            width: 72,
            render: (_: unknown, r: any) =>
              r.builtin ? (
                <Typography.Text type="secondary">内置</Typography.Text>
              ) : (
                <Popconfirm title={`移出 ${r.id}？`} onConfirm={async () => setState(await api.universeRemove(r.id))}>
                  <Button size="small" type="text" danger>
                    移出
                  </Button>
                </Popconfirm>
              ),
          },
        ]}
      />
    </div>
  );
}
