"""仓内保本、回吐平仓。"""

from app.protect import breakeven_price, decide_flatten, decide_lock, giveback_frac, lock_trigger_pct


def test_sl_hit():
    from app.protect import sl_hit

    assert sl_hit("long", 99, 100) is True
    assert sl_hit("long", 101, 100) is False
    assert sl_hit("short", 101, 100) is True
    assert sl_hit("short", 99, 100) is False


def test_lock_after_one_r():
    sl = decide_lock(entry=100, side="long", mark=101.2, sl=99, lev=12)
    assert sl is not None
    assert abs(sl - breakeven_price(100, "long")) < 1e-9


def test_no_lock_before_one_r():
    assert decide_lock(entry=100, side="long", mark=100.5, sl=99, lev=12) is None
    assert decide_lock(entry=100, side="long", mark=100.2, sl=99, lev=12) is None


def test_lock_only_tightens():
    be = breakeven_price(100, "long")
    assert decide_lock(entry=100, side="long", mark=100.6, sl=be + 0.05, lev=12) is None


def test_short_lock():
    sl = decide_lock(entry=100, side="short", mark=98.8, sl=101, lev=12)
    assert sl is not None
    assert sl < 100


def test_flatten_after_giveback():
    assert decide_flatten(entry=100, side="long", mark=100.2, lev=12, mfe=2.0, sl=99) is True


def test_no_flatten_small_peak():
    assert decide_flatten(entry=100, side="long", mark=100.1, lev=12, mfe=0.2, sl=99) is False


def test_flatten_needs_stop():
    assert decide_flatten(entry=100, side="long", mark=100.2, lev=12, mfe=2.0, sl=None) is False


def test_legacy_pct_helpers_still_import():
    assert lock_trigger_pct(12) < lock_trigger_pct(3)
    assert giveback_frac(12) < giveback_frac(3)


def test_retry_target_flatten_skips_when_running():
    from types import SimpleNamespace

    from app.engine import retry_target_flatten

    trader = SimpleNamespace(running=1, stop_reason="权益 10000 达到目标 10000，已全平停手")
    assert retry_target_flatten(None, trader, None, SimpleNamespace(positions=[])) == 0


def test_account_target_hit(monkeypatch):
    from app.config import settings
    from app.engine import account_target_hit

    monkeypatch.setattr(settings, "equity_target", 10000)
    assert account_target_hit(10000) is True
    assert account_target_hit(9999) is False
    monkeypatch.setattr(settings, "equity_target", 0)
    assert account_target_hit(50000) is False


def test_protect_footer_in_prompt():
    from app.prompts import SCOUT_PROMPT, SYSTEM_PROMPT, build_user_prompt

    assert "仓内保护" in SYSTEM_PROMPT
    assert "wake" in SCOUT_PROMPT
    text = build_user_prompt(
        now_iso="t",
        cycle=1,
        network="testnet",
        account_text="a",
        positions_text="ETH long",
        brief_text="b",
        market_text="m",
        news_text="",
        closed_text="",
        trigger="protect",
        scout_text="ETH 回吐",
    )
    assert "trigger=protect" in text
    assert "SCOUT" in text
    assert "回吐平掉" in text
