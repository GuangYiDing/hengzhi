/** 设置抽屉里的新闻源快捷表。完整管理在顶栏「数据与因子」。 */
import { useEffect, useState } from "react";
import { Alert, Button, Input, Space, Switch, Table, Tag, Typography, message } from "antd";
import { api } from "../api";

export default function SourcesPanel({ onOpenFull }: { onOpenFull?: () => void }) {
  const [rows, setRows] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [note, setNote] = useState("");

  function load() {
    api
      .sources("news")
      .then(setRows)
      .catch((e) => message.error(String(e.message || e)));
  }

  useEffect(() => {
    load();
  }, []);

  return (
    <div>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message="新闻、因子、恐慌贪婪 / 多空比等辅助数据，请用顶栏「数据与因子」打开完整配置弹窗。"
        action={
          onOpenFull ? (
            <Button size="small" type="primary" onClick={onOpenFull}>
              打开弹窗
            </Button>
          ) : null
        }
      />
      <Typography.Paragraph type="secondary">
        这里是新闻源快捷开关。关掉的源不再抓取。
      </Typography.Paragraph>
      <Space style={{ marginBottom: 12 }} wrap>
        <Button
          loading={loading}
          onClick={async () => {
            setLoading(true);
            try {
              await api.sourcesProbe();
              message.success("探活完成");
              load();
            } finally {
              setLoading(false);
            }
          }}
        >
          探活
        </Button>
        <Button
          type="primary"
          loading={loading}
          onClick={async () => {
            setLoading(true);
            try {
              const r = await api.sourcesAudit();
              setNote(r.note || "");
              setRows((r.catalog || []).filter((x: any) => (x.group || "news") === "news"));
              message.success("巡检完成");
            } catch (e: any) {
              message.error(String(e.message || e));
            } finally {
              setLoading(false);
            }
          }}
        >
          AI 巡检维护
        </Button>
      </Space>
      {note ? <Typography.Paragraph>{note}</Typography.Paragraph> : null}
      <Table
        rowKey="id"
        size="small"
        pagination={false}
        dataSource={rows}
        columns={[
          { title: "名称", dataIndex: "name" },
          { title: "说明", dataIndex: "desc", ellipsis: true },
          {
            title: "状态",
            width: 90,
            render: (_: unknown, r: any) =>
              r.last_ok == null ? <Tag>未测</Tag> : r.last_ok ? <Tag color="green">通</Tag> : <Tag color="red">失败</Tag>,
          },
          {
            title: "启用",
            width: 80,
            render: (_: unknown, r: any) => (
              <Switch
                checked={!!r.enabled}
                onChange={async (v) => {
                  const next = await api.sourcesToggle(r.id, v);
                  setRows(next.filter((x: any) => (x.group || "news") === "news"));
                }}
              />
            ),
          },
        ]}
      />
      <Typography.Title level={5} style={{ marginTop: 16 }}>
        追加源
      </Typography.Title>
      <Space wrap>
        <Input placeholder="名称" value={name} onChange={(e) => setName(e.target.value)} style={{ width: 140 }} />
        <Input placeholder="https://…/rss" value={url} onChange={(e) => setUrl(e.target.value)} style={{ width: 280 }} />
        <Button
          onClick={async () => {
            if (!name || !url) return;
            const next = await api.sourcesAdd(name, url);
            setRows(next.filter((x: any) => (x.group || "news") === "news"));
            setName("");
            setUrl("");
            message.success("已加入");
          }}
        >
          添加
        </Button>
      </Space>
    </div>
  );
}
