/** 决策标签按真实结果来：预测、成交、改挂单、未下单。 */
import type { Decision } from "./types";

type ActionRow = { action?: { type?: string }; type?: string };

export function isPredictDecision(d?: Decision | null) {
  return (d?.kind || "trade") === "predict";
}

function acceptedType(row: ActionRow | unknown) {
  const act = (row as ActionRow)?.action || (row as ActionRow) || {};
  return act.type || "";
}

export function decisionFillState(d?: Decision | null): "predict" | "filled" | "exits" | "none" {
  if (!d) return "none";
  if (isPredictDecision(d)) return "predict";
  const types = (d.accepted || []).map(acceptedType);
  if (types.some((t) => t === "open" || t === "close")) return "filled";
  if (types.some((t) => t === "update_exits")) return "exits";
  return "none";
}

export function decisionKindText(d?: Decision | null) {
  const s = decisionFillState(d);
  if (s === "predict") return { text: "仅预测 · 未下单", color: "blue" as const };
  if (s === "filled") return { text: "已成交", color: "green" as const };
  if (s === "exits") return { text: "已改挂单 · 无成交", color: "green" as const };
  return { text: "已决策 · 未下单", color: undefined };
}

export function actionOutcomePrefix(d: Decision | null | undefined, row: unknown) {
  if (isPredictDecision(d)) return "预测会";
  const t = acceptedType(row);
  if (t === "update_exits") return "已挂";
  if (t === "open" || t === "close") return "已成交";
  return "已执行";
}

export function emptyDecisionText(d?: Decision | null) {
  if (isPredictDecision(d)) return "预测：空仓观望 · 未下单";
  return "空仓观望 · 未下单";
}

export function decisionKindLabel(d?: Decision | null) {
  return isPredictDecision(d) ? "预测" : "决策";
}
