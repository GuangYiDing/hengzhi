/** 看板数据结构。 */
export type Desk = {
  trader: {
    model: string;
    reasoning_effort?: string;
    network: string;
    running: boolean;
    predicting?: boolean;
    cycle_count: number;
    last_cycle_at: string | null;
    last_error: string | null;
    prompt_version: string;
    safe_mode: boolean;
    circuit?: boolean;
    circuit_reason?: string | null;
    peak_equity?: number | null;
    stop_reason?: string | null;
    equity_target?: number;
    cycle_minutes?: number;
    alloc_usdt?: number;
    running_since?: string | null;
    predicting_since?: string | null;
    next_cycle_at?: string | null;
  };
  desks?: {
    testnet?: { running: boolean; predicting?: boolean; equity: number | null; alloc_usdt: number; equity_target: number };
    mainnet?: { running: boolean; predicting?: boolean; equity: number | null; alloc_usdt: number; equity_target: number };
  };
  account: {
    cash: number;
    equity: number;
    unrealized: number;
    starting_equity: number | null;
    day_pnl: number | null;
    return_pct: number | null;
    drawdown?: number | null;
    day_loss_pct?: number | null;
    peak_equity?: number | null;
    alloc_usdt?: number;
    working_equity?: number;
    used_margin?: number;
    budget_left?: number;
  };
  positions: PositionRow[];
  stats?: {
    n: number;
    wins: number;
    win_rate: number | null;
    pnl: number;
    fees: number;
    avg_r: number | null;
    by_symbol: { symbol: string; n: number; pnl: number; wins: number; win_rate: number | null; fees: number }[];
    by_exit: { reason: string; n: number; pnl: number }[];
  };
  equity_curve: { t: string; equity: number; btc_mark: number | null }[];
  latest_decision: Decision | null;
  recent_fills: FillRow[];
  recent_reviews: ReviewRow[];
  busy: boolean;
  feed_error?: string | null;
  protect?: {
    last_at?: string | null;
    wake?: boolean;
    scout?: { wake?: boolean; why?: string; symbols?: string[]; urgency?: string };
    locked?: { symbol: string; sl: number }[];
    closed?: string[];
  };
  ingest?: {
    ok: boolean | null;
    last_at: string | null;
    error: string | null;
    news: number;
    obs: number;
    memories: number;
  };
  live?: LiveFeed;
  duty?: {
    has_llm?: boolean;
    has_binance?: boolean;
    has_testnet_keys?: boolean;
    has_mainnet_keys?: boolean;
    reasoning_effort?: string;
  };
};

export type LiveFeed = {
  ok: boolean | null;
  last_at: string | null;
  error: string | null;
  news: number;
  factors: any[];
  headlines?: any[];
  fng?: { value?: number; class?: string };
  mcap?: { btc_d?: number };
  watch?: { ts?: string | null; labels?: string[] } | null;
  calendar?: { text?: string; next?: string | null; soon?: boolean; next_hours?: number | null } | null;
};

export type PositionRow = {
  id?: number;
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
  liq_price?: number | null;
  liq_dist_pct?: number | null;
  protect?: string | null;
  sl_order_id?: string | null;
  tp_order_id?: string | null;
};

export type SymbolBookRow = {
  symbol: string;
  stance: "skip" | "hold" | "open_long" | "open_short" | "close" | string;
  why?: string;
  trigger?: string;
  invalidation?: string;
};

export type Decision = {
  id: number;
  cycle: number;
  kind?: string;
  thought: string;
  raw_response?: string;
  user_prompt?: string;
  book?: SymbolBookRow[];
  actions: unknown[];
  accepted: { reason: string; action: unknown }[];
  rejected: { reason: string; action: unknown }[];
  latency_ms: number | null;
  ts: string;
  failed?: boolean;
};

export type FillRow = {
  id: number;
  symbol: string;
  side: string;
  action: string;
  qty: number;
  price: number;
  fee: number;
  reason: string;
  order_id?: string | null;
  client_order_id?: string | null;
  ts: string;
};

export type ReviewRow = {
  id: number;
  kind: string;
  title: string;
  body: string;
  grade: string | null;
  ts: string;
};

export type Health = {
  has_llm?: boolean;
  has_binance?: boolean;
  has_testnet_keys?: boolean;
  has_mainnet_keys?: boolean;
  llm_base_url?: string;
  model: string;
  protocol: string;
  network: string;
  reasoning_effort?: string;
  has_telegram?: boolean;
  has_desk_password?: boolean;
  db_ok?: boolean;
  running?: boolean;
  predicting?: boolean;
  last_cycle_at?: string | null;
  last_cycle_age_sec?: number | null;
  cycle_minutes?: number;
  circuit?: boolean;
  safe_mode?: boolean;
  latest_backup?: string | null;
  scheduler_ok?: boolean;
  next_cycle_at?: string | null;
};

export type AppEventRow = {
  id: number;
  kind: string;
  title: string;
  detail: string;
  symbol?: string | null;
  order_id?: string | null;
  ts: string;
};
