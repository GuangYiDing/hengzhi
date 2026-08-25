/** 决策弹窗里的逐币论点。依据折行，不截断。 */
import { Table, Tag } from "antd";
import type { SymbolBookRow } from "../types";

const STANCE: Record<string, { color: string; text: string }> = {
  skip: { color: "default", text: "观望" },
  hold: { color: "blue", text: "持有" },
  open_long: { color: "green", text: "开多" },
  open_short: { color: "red", text: "开空" },
  close: { color: "orange", text: "平仓" },
};

function Cell({ text }: { text?: string }) {
  return <div className="hz-book-cell">{text || "—"}</div>;
}

export default function BookTable({ rows }: { rows?: SymbolBookRow[] | null }) {
  if (!rows?.length) return null;
  return (
    <Table
      size="small"
      pagination={false}
      rowKey={(r) => r.symbol + (r.stance || "") + (r.why || "")}
      className="hz-book-table"
      style={{ margin: "12px 0" }}
      dataSource={rows}
      columns={[
        {
          title: "品种",
          dataIndex: "symbol",
          width: 72,
          render: (s: string) => String(s || "").replace("USDT", ""),
        },
        {
          title: "结论",
          dataIndex: "stance",
          width: 72,
          render: (v: string) => {
            const m = STANCE[v] || { color: "default", text: v || "—" };
            return <Tag color={m.color}>{m.text}</Tag>;
          },
        },
        { title: "依据", dataIndex: "why", render: (v: string) => <Cell text={v} /> },
        { title: "触发", dataIndex: "trigger", width: 168, render: (v: string) => <Cell text={v} /> },
        { title: "失效", dataIndex: "invalidation", width: 168, render: (v: string) => <Cell text={v} /> },
      ]}
    />
  );
}
