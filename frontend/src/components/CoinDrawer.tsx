/** 点进单币：K 线 + 因子。 */
import { useEffect, useState } from "react";
import { Button, Drawer, Empty, Segmented, Space, Spin, Table, Tag, Typography } from "antd";
import { api } from "../api";
import CandleChart from "./CandleChart";

type Props = {
  symbol: string | null;
  onClose: () => void;
};

export default function CoinDrawer({ symbol, onClose }: Props) {
  const [interval, setInterval] = useState("15m");
  const [loading, setLoading] = useState(false);
  const [data, setData] = useState<any>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (!symbol) return;
    setLoading(true);
    setErr("");
    api
      .chart(symbol, interval)
      .then(setData)
      .catch((e) => setErr(String(e.message || e)))
      .finally(() => setLoading(false));
  }, [symbol, interval]);

  return (
    <Drawer title={symbol ? `${symbol} 行情与因子` : "行情"} width={860} open={!!symbol} onClose={onClose}>
      <Space style={{ marginBottom: 12 }}>
        <Segmented
          value={interval}
          onChange={(v) => setInterval(String(v))}
          options={[
            { label: "15 分", value: "15m" },
            { label: "1 小时", value: "1h" },
            { label: "4 小时", value: "4h" },
            { label: "日线", value: "1d" },
          ]}
        />
        <Button size="small" onClick={() => symbol && api.chart(symbol, interval).then(setData)}>
          刷新
        </Button>
      </Space>
      {loading ? <Spin /> : null}
      {err ? <Typography.Text type="danger">{err}</Typography.Text> : null}
      {!loading && data?.bars?.length ? <CandleChart bars={data.bars} /> : !loading ? <Empty description="无 K 线" /> : null}
      <Typography.Title level={5} style={{ marginTop: 20 }}>
        因子
      </Typography.Title>
      <Table
        size="small"
        pagination={false}
        rowKey="name"
        dataSource={data?.factors || []}
        columns={[
          { title: "因子", dataIndex: "name" },
          {
            title: "值",
            dataIndex: "value",
            render: (v: number | null) => (v == null ? "—" : Number(v).toPrecision(6)),
          },
          {
            title: "解读",
            dataIndex: "hint",
            render: (h: string) => {
              const color = h === "超买" || h === "多头拥挤" ? "red" : h === "超卖" || h === "空头拥挤" ? "green" : "default";
              return <Tag color={color}>{h}</Tag>;
            },
          },
        ]}
      />
    </Drawer>
  );
}
