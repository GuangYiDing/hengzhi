/** 决策弹窗：结论、提示词、原文分页，避免一长条滚到底。 */
import { useEffect, useState } from "react";
import { Tabs, Tag, Typography } from "antd";
import type { Decision } from "../types";
import BookTable from "./BookTable";
import { actionOutcomePrefix, decisionKindText, emptyDecisionText, isPredictDecision } from "../decisionStatus";

function isPredict(d: Decision) {
  return isPredictDecision(d);
}

function actionLabel(row: { action?: unknown; reason?: string }) {
  const act = (row?.action || {}) as { type?: string; side?: string; symbol?: string; leverage?: number };
  const t = act.type;
  if (t === "open") return `开${act.side === "short" ? "空" : "多"} ${act.symbol || ""} ${act.leverage || ""}x`;
  if (t === "close") return `平仓 ${act.symbol || ""}`;
  if (t === "update_exits") return `改止盈止损 ${act.symbol || ""}`;
  return t || "观望";
}

export default function DecisionDetail({
  decision,
  showMaterials = false,
  materialsLoading = false,
}: {
  decision: Decision;
  showMaterials?: boolean;
  materialsLoading?: boolean;
}) {
  const [tab, setTab] = useState("verdict");
  useEffect(() => {
    setTab("verdict");
  }, [decision.id]);

  const predict = isPredict(decision);
  const verdict = (
    <div className="hz-dec-pane">
      <div style={{ marginBottom: 8 }}>
        <Tag color={decisionKindText(decision).color}>{decisionKindText(decision).text}</Tag>
        {(decision.accepted || []).length ? (
          (decision.accepted || []).map((a, i) => (
            <Tag key={"c" + i} color={predict ? "blue" : "green"}>
              {actionOutcomePrefix(decision, a)} {actionLabel(a)}
            </Tag>
          ))
        ) : (
          <Tag>{emptyDecisionText(decision)}</Tag>
        )}
      </div>
      <Typography.Paragraph className="hz-thought">{decision.thought || "（无总判断）"}</Typography.Paragraph>
      <BookTable rows={decision.book} />
      {(decision.accepted || []).map((a, i) => (
        <Tag key={"ok" + i} color="success" style={{ marginBottom: 6 }}>
          {predict ? "过风控" : "通过"} {a.reason}
        </Tag>
      ))}
      {(decision.rejected || []).map((a, i) => (
        <Tag key={"r" + i} color="warning" style={{ marginBottom: 6 }}>
          驳回 {a.reason}
        </Tag>
      ))}
    </div>
  );

  if (!showMaterials) return verdict;

  return (
    <Tabs
      activeKey={tab}
      onChange={setTab}
      items={[
        { key: "verdict", label: "结论", children: verdict },
        {
          key: "prompt",
          label: "提示词",
          children:
            decision.user_prompt != null ? (
              <pre className="mono hz-dec-pre">{decision.user_prompt}</pre>
            ) : (
              <Typography.Text type="secondary">{materialsLoading ? "正在加载完整提示…" : "没有保存提示词"}</Typography.Text>
            ),
        },
        {
          key: "raw",
          label: "原文",
          children: decision.raw_response ? (
            <pre className="mono hz-dec-pre">{decision.raw_response}</pre>
          ) : (
            <Typography.Text type="secondary">{materialsLoading ? "正在加载…" : "没有模型原文"}</Typography.Text>
          ),
        },
      ]}
    />
  );
}
