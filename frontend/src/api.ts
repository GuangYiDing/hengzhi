/** 后端 API 封装。带 cookie，管理台才能改配置。 */

const j = async (r: Response) => {
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const msg =
      typeof data.detail === "string"
        ? data.detail
        : data.detail
          ? JSON.stringify(data.detail)
          : r.statusText;
    const err = new Error(msg) as Error & { status?: number };
    err.status = r.status;
    throw err;
  }
  return data;
};

function call(url: string, init: RequestInit = {}) {
  return fetch(url, { credentials: "include", ...init }).then(j);
}

function post(url: string, body?: unknown) {
  return call(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
}

export const api = {
  me: () => call("/api/auth/me"),
  login: (password: string) => post("/api/auth/login", { password }),
  logout: () => post("/api/auth/logout"),
  publicBoard: () => call("/api/public"),
  health: () => call("/api/health"),
  settings: () => call("/api/settings"),
  preflight: () => call("/api/preflight"),
  testBinance: (body: Record<string, string>) => post("/api/binance/test", body),
  testLlm: (body: Record<string, string>) => post("/api/llm/test", body),
  setup: (body: Record<string, string>) => post("/api/setup", body),
  desk: () => call("/api/desk"),
  start: (network?: string) => post("/api/desk/start", network ? { network } : {}),
  stop: (network?: string) => post("/api/desk/stop", network ? { network } : {}),
  startPredict: (network?: string) => post("/api/desk/predict", network ? { network } : {}),
  stopPredict: (network?: string) => post("/api/desk/predict/stop", network ? { network } : {}),
  predictOnce: () => post("/api/desk/predict/once"),
  cycle: () => post("/api/desk/cycle"),
  flatten: () => post("/api/desk/flatten"),
  closeSymbol: (symbol: string) => post("/api/desk/close", { symbol }),
  reset: () => post("/api/desk/reset", { wipe: "journal" }),
  market: () => call("/api/market"),
  chart: (symbol: string, interval = "15m") =>
    call(`/api/market/${symbol}/chart?interval=${interval}&limit=80`),
  factors: () => call("/api/factors"),
  setNetwork: (network: string, i_understand_mainnet = "") =>
    post("/api/network", { network, i_understand_mainnet }),
  sources: (group?: string) => call(group ? `/api/sources?group=${group}` : "/api/sources"),
  sourcesToggle: (id: string, enabled: boolean) => post("/api/sources/toggle", { id, enabled }),
  sourcesAdd: (name: string, url: string, group = "news") =>
    post("/api/sources/add", { name, url, kind: "rss", group }),
  sourcesProbe: () => post("/api/sources/probe"),
  sourcesAudit: () => post("/api/sources/audit"),
  aux: () => call("/api/aux"),
  live: () => call("/api/live"),
  universe: () => call("/api/universe"),
  universeListed: () => call("/api/universe/listed"),
  universeMode: (mode: string) => post("/api/universe/mode", { mode }),
  universeToggle: (id: string, enabled: boolean) => post("/api/universe/toggle", { id, enabled }),
  universeAdd: (symbol: string) => post("/api/universe/add", { symbol }),
  universeRemove: (symbol: string) => post("/api/universe/remove", { symbol }),
  universeAccept: (symbol: string) => post("/api/universe/accept", { symbol }),
  universeReject: (symbol: string) => post("/api/universe/reject", { symbol }),
  universeAcceptAll: () => post("/api/universe/accept-all"),
  universeAiPick: () => post("/api/universe/ai-pick"),
  decisions: () => call("/api/decisions?limit=40"),
  decision: (id: number) => call(`/api/decisions/${id}`),
  fills: () => call("/api/fills"),
  events: () => call("/api/events?limit=40"),
  backups: () => call("/api/desk/backups"),
  restoreBackup: (name: string, replaceLive = false) =>
    post("/api/desk/backups/restore", { name, replace_live: replaceLive }),
  reviews: () => call("/api/reviews"),
  sessionReview: () => post("/api/reviews/session"),
  stats: () => call("/api/stats"),
  telegramTest: (body?: { telegram_bot_token?: string; telegram_chat_id?: string }) =>
    post("/api/telegram/test", body || {}),
  news: () => call("/api/news"),
  newsRefresh: () => post("/api/news/refresh"),
  memories: () => call("/api/memories"),
  pin: (id: number, pin: number) => post(`/api/memories/${id}/pin`, { pin }),
  deleteMemory: (id: number) => call(`/api/memories/${id}`, { method: "DELETE" }),
};
