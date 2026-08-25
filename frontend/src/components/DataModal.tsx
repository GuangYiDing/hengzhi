/** 顶栏「数据与因子」：新闻源、因子、辅助决策，可开关 / 探活 / AI 巡检。 */
import { useEffect, useMemo, useState } from "react";
import {
  Alert,
  Button,
  Input,
  Modal,
  Space,
  Statistic,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
  message,
} from "antd";
import { api } from "../api";

type Row = {
  id: string;
  name: string;
  group?: string;
  kind?: string;
  url?: string;
  desc?: string;
  enabled?: boolean;
  builtin?: boolean;
  last_ok?: boolean | null;
  last_error?: string | null;
  last_value?: string | null;
};

type Props = {
  open: boolean;
  onClose: () => void;
};

const FACTOR_FIELD: Record<string, string> = {
  factor_rsi: "rsi",
  factor_rsi7: "rsi7",
  factor_macd: "macd",
  factor_macd_signal: "macd_signal",
  factor_ema20: "ema20",
  factor_ema50: "ema50",
  factor_sma20: "sma20",
  factor_atr: "atr",
  factor_roc10: "roc10",
  factor_stoch: "stoch_k",
  factor_boll_width: "boll_width",
  factor_boll_pctb: "boll_pctb",
  factor_vol_ratio: "vol_ratio",
  factor_vwap: "vwap_dev",
  factor_obv: "obv",
  factor_funding: "funding",
  factor_oi: "oi",
  factor_ls: "long_short",
  factor_basis: "basis",
};

export default function DataModal({ open, onClose }: Props) {
  const [rows, setRows] = useState<Row[]>([]);
  const [loading, setLoading] = useState(false);
  const [note, setNote] = useState("");
  const [applied, setApplied] = useState<any[]>([]);
  const [aux, setAux] = useState<any>(null);
  const [factors, setFactors] = useState<any[]>([]);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [tab, setTab] = useState("news");

  function loadCatalog() {
    return api.sources().then(setRows).catch((e) => message.error(String(e.message || e)));
  }

  function loadPreview() {
    setPreviewLoading(true);
    Promise.all([
      api.aux().then(setAux).catch(() => setAux(null)),
      api.factors().then(setFactors).catch(() => setFactors([])),
    ]).finally(() => setPreviewLoading(false));
  }

  useEffect(() => {
    if (!open) return;
    setNote("");
    setApplied([]);
    loadCatalog();
    loadPreview();
  }, [open]);

  const preview = useMemo(() => {
    const map: Record<string, string> = {};
    for (const it of aux?.items || []) {
      if (it?.id && (it.text || it.error)) map[it.id] = it.text || `失败 ${it.error}`;
    }
    for (const [fid, field] of Object.entries(FACTOR_FIELD)) {
      if (!factors.length) continue;
      map[fid] = factors
        .map((r) => {
          const v = r[field];
          const short = String(r.symbol || "").replace("USDT", "");
          return `${short}=${v == null ? "—" : Number(v).toPrecision(4)}`;
        })
        .join("  ");
    }
    return map;
  }, [aux, factors]);

  const fng = (aux?.items || []).find((x: any) => x.id === "aux_fng");
  const mcap = (aux?.items || []).find((x: any) => x.id === "aux_mktcap");

  async function probe() {
    setLoading(true);
    try {
      await api.sourcesProbe();
      message.success("探活完成");
      await loadCatalog();
      loadPreview();
    } catch (e: any) {
      message.error(String(e.message || e));
    } finally {
      setLoading(false);
    }
  }

  async function audit() {
    setLoading(true);
    try {
      const r = await api.sourcesAudit();
      setNote(r.note || "");
      setApplied(r.applied || []);
      setRows(r.catalog || []);
      loadPreview();
      message.success("巡检完成");
    } catch (e: any) {
      message.error(String(e.message || e));
    } finally {
      setLoading(false);
    }
  }

  function groupRows(g: string) {
    return rows.filter((r) => (r.group || "news") === g);
  }

  function counts(g: string) {
    const list = groupRows(g);
    return `${list.filter((x) => x.enabled).length}/${list.length}`;
  }

  return (
    <Modal
      title="数据与因子"
      open={open}
      onCancel={onClose}
      width={960}
      footer={<Button onClick={onClose}>关闭</Button>}
      styles={{ body: { maxHeight: "72vh", overflow: "auto" } }}
    >
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="新闻、因子、辅助数据都在这里管。关掉的源不会喂给模型。交易品种请到设置里配置。"
      />
      <Space style={{ marginBottom: 12 }} wrap>
        <Button loading={loading} onClick={probe}>
          探活全部
        </Button>
        <Button type="primary" loading={loading} onClick={audit}>
          AI 巡检维护
        </Button>
        <Button
          onClick={() => {
            loadCatalog();
            loadPreview();
          }}
        >
          刷新预览
        </Button>
      </Space>
      <Space size={24} style={{ marginBottom: 12 }} wrap>
        <Statistic title="恐慌贪婪" value={fng?.data?.value ?? "—"} suffix={fng?.data?.class || ""} />
        <Statistic
          title="BTC 占比"
          value={mcap?.data?.btc_d != null ? Number(mcap.data.btc_d).toFixed(1) : "—"}
          suffix={mcap?.data?.btc_d != null ? "%" : ""}
        />
        <Statistic title="新闻源" value={counts("news")} />
        <Statistic title="因子" value={counts("factor")} />
        <Statistic title="辅助" value={counts("aux")} />
      </Space>
      {note ? <Typography.Paragraph>{note}</Typography.Paragraph> : null}
      {applied.length ? (
        <div style={{ marginBottom: 8 }}>
          {applied.map((a, i) => (
            <Tag key={i}>
              {a.op} {a.id}
            </Tag>
          ))}
        </div>
      ) : null}
      <Tabs
        activeKey={tab}
        onChange={setTab}
        items={[
          {
            key: "news",
            label: `新闻源 ${counts("news")}`,
            children: (
              <>
                <Typography.Paragraph type="secondary">
                  标题会打上 BTC/ETH 等标签，持仓相关优先进入提示词。加密源默认开，宏观源默认关。目录复用了 Hyper-Alpha-Arena 里仍可用的地址，失效的已改址或关掉。
                </Typography.Paragraph>
                <SourceTable rows={groupRows("news")} onRows={setRows} preview={preview} previewLoading={previewLoading} />
                <Typography.Title level={5} style={{ marginTop: 16 }}>
                  追加新闻源
                </Typography.Title>
                <Space wrap>
                  <Input placeholder="名称" value={name} onChange={(e) => setName(e.target.value)} style={{ width: 140 }} />
                  <Input placeholder="https://…/rss" value={url} onChange={(e) => setUrl(e.target.value)} style={{ width: 320 }} />
                  <Button
                    onClick={async () => {
                      if (!name || !url) return;
                      const next = await api.sourcesAdd(name, url);
                      setRows(next);
                      setName("");
                      setUrl("");
                      message.success("已加入");
                    }}
                  >
                    添加
                  </Button>
                </Space>
              </>
            ),
          },
          {
            key: "factor",
            label: `因子 ${counts("factor")}`,
            children: (
              <>
                <Typography.Paragraph type="secondary">
                  由当前网络的 K 线/资金费/持仓量在本地计算。含 Hyper-Alpha-Arena 那套 RSI7/Stoch/布林/量比等。关掉后模型在 MARKET 块里看不到该项，K 线弹窗仍展示全部。
                </Typography.Paragraph>
                <SourceTable rows={groupRows("factor")} onRows={setRows} preview={preview} previewLoading={previewLoading} />
              </>
            ),
          },
          {
            key: "aux",
            label: `辅助决策 ${counts("aux")}`,
            children: (
              <>
                <Typography.Paragraph type="secondary">
                  情绪与持仓结构取自主网公开接口，和测试网账户无关。多空比、主动买卖、市值占比用来辅助判断拥挤与风险偏好。
                </Typography.Paragraph>
                <SourceTable
                  rows={groupRows("aux")}
                  onRows={(next) => {
                    setRows(next);
                    loadPreview();
                  }}
                  preview={preview}
                  previewLoading={previewLoading}
                />
              </>
            ),
          },
        ]}
      />
    </Modal>
  );
}

function SourceTable({
  rows,
  onRows,
  preview,
  previewLoading,
}: {
  rows: Row[];
  onRows: (rows: Row[]) => void;
  preview: Record<string, string>;
  previewLoading?: boolean;
}) {
  return (
    <Table
      rowKey="id"
      size="small"
      pagination={false}
      dataSource={rows}
      columns={[
        {
          title: "名称",
          dataIndex: "name",
          width: 150,
          render: (n: string, r: Row) => (
            <div>
              <div>{n}</div>
              {r.builtin ? (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  内置
                </Typography.Text>
              ) : null}
            </div>
          ),
        },
        {
          title: "说明",
          dataIndex: "desc",
          render: (d: string) => <Typography.Text type="secondary">{d || "—"}</Typography.Text>,
        },
        {
          title: "最近值",
          render: (_: unknown, r: Row) => {
            const text = r.last_value || preview[r.id] || "";
            if (!text) {
              return <Typography.Text type="secondary">{previewLoading ? "加载中" : "未拉过"}</Typography.Text>;
            }
            return (
              <Tooltip title={text}>
                <Typography.Text style={{ fontSize: 12 }}>{text.length > 48 ? text.slice(0, 48) + "…" : text}</Typography.Text>
              </Tooltip>
            );
          },
        },
        {
          title: "状态",
          width: 88,
          render: (_: unknown, r: Row) =>
            r.last_ok == null ? (
              <Tag>未测</Tag>
            ) : r.last_ok ? (
              <Tag color="green">通</Tag>
            ) : (
              <Tooltip title={r.last_error || ""}>
                <Tag color="red">失败</Tag>
              </Tooltip>
            ),
        },
        {
          title: "启用",
          width: 72,
          render: (_: unknown, r: Row) => (
            <Switch
              checked={!!r.enabled}
              onChange={async (v) => {
                const next = await api.sourcesToggle(r.id, v);
                onRows(next);
              }}
            />
          ),
        },
      ]}
    />
  );
}
