/** 记忆列表：分类标签、正文、操作分行对齐。 */
import { Button, Empty, Popconfirm, Space, Tag, Tooltip, Typography, message } from "antd";
import { DeleteOutlined, PushpinOutlined } from "@ant-design/icons";
import { api } from "../api";

const KIND: Record<string, { label: string; color: string }> = {
  rule: { label: "规则", color: "default" },
  goal: { label: "目标", color: "gold" },
  digest: { label: "简报", color: "cyan" },
  regime: { label: "盘面", color: "purple" },
  lesson: { label: "教训", color: "green" },
  symbol_note: { label: "品种", color: "orange" },
  playbook: { label: "剧本", color: "blue" },
};

function kindMeta(m: { kind: string; source?: string }): { label: string; color: string } {
  if (m.kind === "playbook" && m.source === "verified") {
    return { label: "已验证剧本", color: "blue" };
  }
  if (m.kind === "playbook") {
    return { label: "本轮计划", color: "default" };
  }
  return KIND[m.kind] || { label: m.kind, color: "default" };
}

function sourceNote(source: string | undefined): string | null {
  if (source === "standing") return "内置纪律";
  if (source === "verified") return "成交后钉住";
  if (source === "working") return "未成交";
  if (source === "review") return "复盘结晶";
  if (source === "cycle") return "模型提案";
  if (source === "ingest") return "采集更新";
  return null;
}

export default function MemoryList({ rows, onChange }: { rows: any[]; onChange: () => void }) {
  if (!rows.length) {
    return (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="记忆为空。纪律会自动钉住；未成交的计划不进入长期记忆。"
      />
    );
  }
  return (
    <div className="hz-tab-scroll hz-mem-list">
      {rows.map((m) => {
        const meta = kindMeta(m);
        const note = sourceNote(m.source);
        return (
          <div key={m.id} className={"hz-mem" + (m.pin ? " is-pin" : "")}>
            <div className="hz-mem-bar">
              <Space size={8} wrap>
                <Tag color={meta.color}>{meta.label}</Tag>
                {m.symbol ? <Tag>{m.symbol}</Tag> : null}
                {note ? (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {note}
                  </Typography.Text>
                ) : null}
              </Space>
              <Space size={4} className="hz-mem-ops">
                <Tooltip title={m.pin ? "取消钉选" : "钉选"}>
                  <Button
                    size="small"
                    type={m.pin ? "primary" : "text"}
                    icon={<PushpinOutlined />}
                    onClick={() => api.pin(m.id, m.pin ? 0 : 1).then(onChange)}
                  />
                </Tooltip>
                <Popconfirm
                  title="删除这条记忆？"
                  onConfirm={() =>
                    api.deleteMemory(m.id).then(() => {
                      message.success("已删除");
                      onChange();
                    })
                  }
                >
                  <Button size="small" type="text" danger icon={<DeleteOutlined />} />
                </Popconfirm>
              </Space>
            </div>
            <MemoryBody kind={m.kind} content={m.content || ""} />
          </div>
        );
      })}
    </div>
  );
}

function MemoryBody({ kind, content }: { kind: string; content: string }) {
  const lines = splitContent(kind, content);
  if (lines.length > 1) {
    return (
      <ul className="hz-mem-items">
        {lines.map((line, i) => (
          <li key={i}>{line}</li>
        ))}
      </ul>
    );
  }
  return <div className="hz-mem-text">{content}</div>;
}

function splitContent(kind: string, content: string): string[] {
  const raw = content.trim();
  if (!raw) return [];
  if (raw.includes("\n")) {
    return raw.split("\n").map((s) => s.trim()).filter(Boolean);
  }
  if (kind === "digest" && /；|;/.test(raw)) {
    return raw.split(/；|;/).map((s) => s.replace(/^[\w.-]+:/, (m) => m.slice(0, -1) + " · ").trim()).filter(Boolean);
  }
  if (kind === "regime") {
    const parts = raw
      .split(/(?=恐慌贪婪|BTC\/USDT|24小时|全局多空|大户账户|大户持仓|主动买卖)/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (parts.length > 1) return parts;
  }
  return [raw];
}
