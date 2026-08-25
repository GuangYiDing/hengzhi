"""全局配置。正式网必须显式解锁，默认测试网。"""

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)

class Settings(BaseSettings):
    """从环境变量与 .env 读取运行参数。"""

    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        extra="ignore",
        populate_by_name=True,
    )

    # 自定义模型：OpenAI 兼容 Responses API（POST /v1/responses）
    llm_api_key: str = Field(default="", validation_alias=AliasChoices("LLM_API_KEY", "XAI_API_KEY"))
    llm_base_url: str = Field(
        default="https://api.x.ai/v1",
        validation_alias=AliasChoices("LLM_BASE_URL", "XAI_BASE_URL"),
    )
    llm_model: str = Field(
        default="grok-4.6",
        validation_alias=AliasChoices("LLM_MODEL", "XAI_MODEL"),
    )
    llm_reasoning_effort: str = Field(
        default="high",
        validation_alias=AliasChoices("LLM_REASONING_EFFORT", "XAI_REASONING_EFFORT"),
    )
    # 模型上下文窗口（token）。只当打包上限，不会按这个数去塞满。
    llm_context_tokens: int = Field(
        default=500000,
        validation_alias=AliasChoices("LLM_CONTEXT_TOKENS"),
    )

    binance_network: str = "testnet"
    binance_testnet_api_key: str = Field(default="", validation_alias=AliasChoices("BINANCE_TESTNET_API_KEY"))
    binance_testnet_api_secret: str = Field(default="", validation_alias=AliasChoices("BINANCE_TESTNET_API_SECRET"))
    binance_mainnet_api_key: str = Field(default="", validation_alias=AliasChoices("BINANCE_MAINNET_API_KEY"))
    binance_mainnet_api_secret: str = Field(default="", validation_alias=AliasChoices("BINANCE_MAINNET_API_SECRET"))
    # 旧字段：仅作迁移，新配置请用上面两套。
    binance_api_key: str = ""
    binance_api_secret: str = ""
    binance_testnet_base: str = "https://testnet.binancefuture.com"
    binance_mainnet_base: str = "https://fapi.binance.com"
    i_understand_mainnet: str = "no"

    db_path: str = str(DATA_DIR / "aibi.db")
    host: str = "127.0.0.1"
    port: int = 8000

    universe: tuple[str, ...] = (
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "BNBUSDT",
        "DOGEUSDT",
        "XRPUSDT",
    )
    intervals: tuple[str, ...] = ("15m", "1h", "4h")
    kline_limit: int = 80
    taker_fee: float = 0.0004
    # 模型定方向和失效价；代码按本金把仓位裁到这些上限以内，只缩小不放大。
    risk_pct: float = 0.01
    max_leverage: int = 8
    max_positions: int = 4
    max_margin_pct: float = 0.15
    max_total_margin_pct: float = 0.40
    max_total_risk_pct: float = 0.03
    maintenance_ratio: float = 0.02
    min_stop_to_fee: float = 3.0
    lock_r: float = 1.0
    giveback_r: float = 1.5
    giveback_retrace_r: float = 0.7
    # 已废弃，读入但不执行：小时开仓上限、默认止损%、最短持仓、止损冷却。
    max_entries_per_hour: int = 4
    default_stop_pct: float = 0.03
    min_hold_cycles: int = 1
    sl_cooldown_cycles: int = 2
    near_sl_frac: float = 0.20
    recv_window: int = 5000
    max_day_loss_pct: float = 0.05
    max_drawdown_pct: float = 0.12
    watch_funding: float = 0.0004
    watch_oi_pct: float = 0.08
    watch_fng_jump: float = 12.0
    watch_chg_24h: float = 7.0
    liq_warn_pct: float = 0.04
    watchdog_minutes: int = 20
    # 例行决策间隔（分钟）。新闻/异动仍会提前叫醒。
    cycle_minutes: int = 10
    # 权益达到该值则全平停手；0 表示不启用。旧字段，新配置请用分网目标。
    equity_target: float = 0.0
    # 分配给 AI 的保证金上限（USDT）。0 表示不限制，用账户全部。
    testnet_alloc_usdt: float = 0.0
    mainnet_alloc_usdt: float = 0.0
    testnet_equity_target: float = 0.0
    mainnet_equity_target: float = 0.0
    blackout_hours_before: float = 2.0
    blackout_hours_after: float = 1.0

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    # 管理台密码。空则仅本机直连可进后台；上线必须填写。
    desk_password: str = ""
    desk_cookie_secure: str = "auto"

    def model_post_init(self, _ctx) -> None:
        """旧的一对密钥迁到当前网络，测试网/正式网之后分开存。"""
        legacy_k = (self.binance_api_key or "").strip()
        legacy_s = (self.binance_api_secret or "").strip()
        if not legacy_k:
            return
        if self.is_mainnet and not (self.binance_mainnet_api_key or "").strip():
            object.__setattr__(self, "binance_mainnet_api_key", legacy_k)
            object.__setattr__(self, "binance_mainnet_api_secret", legacy_s)
        elif not self.is_mainnet and not (self.binance_testnet_api_key or "").strip():
            object.__setattr__(self, "binance_testnet_api_key", legacy_k)
            object.__setattr__(self, "binance_testnet_api_secret", legacy_s)

    def public_bind_blocked(self) -> bool:
        """对外网卡监听却没设管理密码。本机 127.0.0.1 可以不设。"""
        host = (self.host or "").strip().lower()
        loopback = host in {"127.0.0.1", "localhost", "::1", ""}
        if loopback:
            return False
        return not (self.desk_password or "").strip()

    def normalized_context_tokens(self) -> int:
        """允许的窗口档：128k / 256k / 500k / 1M。"""
        return normalize_context_tokens(self.llm_context_tokens)

    def user_prompt_budget(self) -> int:
        """user 提示字符软顶。大约 1.2–2 万 token，远小于窗口。"""
        window = self.normalized_context_tokens()
        if window >= 1_000_000:
            return 32000
        if window >= 500_000:
            return 28000
        if window >= 256_000:
            return 24000
        return 20000

    def live_cycle_minutes(self) -> int:
        try:
            n = int(self.cycle_minutes)
        except (TypeError, ValueError):
            n = 10
        if n < 1:
            return 1
        return min(60, n)

    @property
    def is_mainnet(self) -> bool:
        """是否正式网。"""
        return self.binance_network.strip().lower() == "mainnet"

    @property
    def mainnet_unlocked(self) -> bool:
        """正式网是否已显式解锁。"""
        return self.i_understand_mainnet.strip().lower() in {"yes", "true", "1"}

    @property
    def fapi_base(self) -> str:
        """当前网络的 REST 根地址。"""
        if self.is_mainnet:
            return self.binance_mainnet_base.rstrip("/")
        return self.binance_testnet_base.rstrip("/")

    @property
    def active_api_key(self) -> str:
        """当前网络正在用的 Key。"""
        if self.is_mainnet:
            return (self.binance_mainnet_api_key or self.binance_api_key or "").strip()
        return (self.binance_testnet_api_key or self.binance_api_key or "").strip()

    @property
    def active_api_secret(self) -> str:
        """当前网络正在用的 Secret。"""
        if self.is_mainnet:
            return (self.binance_mainnet_api_secret or self.binance_api_secret or "").strip()
        return (self.binance_testnet_api_secret or self.binance_api_secret or "").strip()


CONTEXT_WINDOWS = (128_000, 256_000, 500_000, 1_000_000)


def normalize_context_tokens(raw) -> int:
    """收到非法值时落到最接近的档。"""
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = 500_000
    if n <= 0:
        n = 500_000
    return min(CONTEXT_WINDOWS, key=lambda x: abs(x - n))


settings = Settings()
