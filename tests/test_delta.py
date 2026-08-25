"""已知新闻 vs 新到、行情相对上轮的变化。"""

from app.delta import format_changed, format_news_delta, news_key, parse_marks, titles_from_prompt
from app.prompts import build_user_prompt
from app.schemas import Bar, IndicatorSet, SymbolMarket


def test_titles_from_old_and_split_news():
    old = """NEWS
- 11:00 CoinDesk [BTCUSDT] BTC站上8万
- 11:01 律动 [-] 巨鲸空单被打穿
BRIEF
"""
    assert news_key("BTC站上8万") in titles_from_prompt(old)
    split = """NEWS
NEW
(无新标题)
KNOWN
仍在 2 条，勿复述：BTC站上8万；巨鲸空单被打穿
BRIEF
"""
    keys = titles_from_prompt(split)
    assert news_key("BTC站上8万") in keys
    assert news_key("巨鲸空单被打穿") in keys


def test_parse_marks_and_changed(monkeypatch):
    prev = """MARKET
BTCUSDT mark=81270 funding=0
  15m O=81000 H=81300 L=80900 C=81270 RSI=72 MACD_h=1.2
SOLUSDT mark=100
  15m C=100 RSI=55 MACD_h=0.2
"""
    marks = parse_marks(prev)
    assert marks["BTCUSDT"]["mark"] == 81270
    assert marks["BTCUSDT"]["rsi"] == 72
    monkeypatch.setattr("app.delta.active_symbols", lambda: ("BTCUSDT", "SOLUSDT"))
    bar = Bar(open=1, high=2, low=0.5, close=80595, volume=1, open_time=0)
    btc = SymbolMarket(
        symbol="BTCUSDT",
        mark=80595,
        by_interval={"15m": IndicatorSet(rsi=71, macd_hist=-0.4, bar=bar)},
    )
    sol_bar = Bar(open=1, high=2, low=0.5, close=100.1, volume=1, open_time=0)
    sol = SymbolMarket(
        symbol="SOLUSDT",
        mark=100.1,
        by_interval={"15m": IndicatorSet(rsi=55, macd_hist=0.2, bar=sol_bar)},
    )
    text = format_changed(
        {"BTCUSDT": btc, "SOLUSDT": sol},
        prev,
        [{"symbol": "BTCUSDT", "trigger": "15m收盘跌破80600"}],
    )
    assert "BTC" in text
    assert "80595" in text
    assert "疑似触及 80600" in text
    assert "MACD_h 转负" in text
    assert "其余 1 个币" in text


def test_changed_flags_far_and_near_trigger(monkeypatch):
    prev = """MARKET
BTCUSDT mark=81000
  15m C=81000 RSI=50 MACD_h=0.1
ETHUSDT mark=2488
  15m C=2488 RSI=50 MACD_h=0.1
"""
    monkeypatch.setattr("app.delta.active_symbols", lambda: ("BTCUSDT", "ETHUSDT"))
    btc = SymbolMarket(
        symbol="BTCUSDT",
        mark=81000,
        by_interval={"15m": IndicatorSet(rsi=50, macd_hist=0.1, bar=Bar(open=1, high=2, low=0.5, close=81000, volume=1, open_time=0))},
    )
    eth = SymbolMarket(
        symbol="ETHUSDT",
        mark=2488,
        by_interval={"15m": IndicatorSet(rsi=50, macd_hist=0.1, bar=Bar(open=1, high=2, low=0.5, close=2488, volume=1, open_time=0))},
    )
    text = format_changed(
        {"BTCUSDT": btc, "ETHUSDT": eth},
        prev,
        [
            {"symbol": "BTCUSDT", "stance": "skip", "trigger": "15m回踩站稳79800"},
            {"symbol": "ETHUSDT", "stance": "skip", "trigger": "15m收盘站稳2480"},
        ],
    )
    assert "过远应重写" in text
    assert "应开" in text
    assert "全 skip" in text


def test_no_change_when_flat(monkeypatch):
    prev = """MARKET
BTCUSDT mark=100
  15m C=100 RSI=50 MACD_h=0.1
"""
    monkeypatch.setattr("app.delta.active_symbols", lambda: ("BTCUSDT",))
    bar = Bar(open=1, high=2, low=0.5, close=100.05, volume=1, open_time=0)
    btc = SymbolMarket(
        symbol="BTCUSDT",
        mark=100.05,
        by_interval={"15m": IndicatorSet(rsi=51, macd_hist=0.1, bar=bar)},
    )
    text = format_changed({"BTCUSDT": btc}, prev, [])
    assert "无显著" in text or "不足" in text


def test_news_delta_splits_known(monkeypatch):
    from app.db import SessionLocal, ensure_schema
    from app.models import NewsItem, utcnow

    ensure_schema()
    db = SessionLocal()
    try:
        db.query(NewsItem).delete()
        now = utcnow()
        db.add(NewsItem(source="CoinDesk", external_id="d1", title="BTC站上8万", symbols='["BTCUSDT"]', fetched_at=now))
        db.add(NewsItem(source="律动", external_id="d2", title="全新突发利空", symbols="[]", fetched_at=now))
        db.commit()
        prev = "NEWS\n- 10:00 CoinDesk [BTCUSDT] BTC站上8万\n"
        text = format_news_delta(db, ["BTCUSDT"], ["BTCUSDT"], prev)
        assert "NEW" in text
        assert "全新突发利空" in text
        assert "KNOWN" in text
        assert "勿复述" in text
        assert "BTC站上8万" in text
    finally:
        db.close()


def test_prompt_has_changed_block():
    text = build_user_prompt(
        now_iso="t",
        cycle=2,
        network="testnet",
        account_text="a",
        positions_text="",
        brief_text="b",
        market_text="m",
        news_text="NEW\n(无新标题)\nKNOWN\n仍在 1 条，勿复述：旧闻",
        closed_text="",
        change_text="- BTC mark 81270→80595",
    )
    assert "\nNEWS\n" in text
    assert "\nCHANGED\n" in text
    assert text.find("\nNEWS\n") < text.find("\nCHANGED\n")
    assert text.find("\nCHANGED\n") < text.find("\nMARKET\n")
    assert "无新标题" in text
