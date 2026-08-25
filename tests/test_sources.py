"""数据源目录：分组、合并内置、因子开关影响提示词。"""

import json

from app.market import fmt_market_block
from app.prompts import build_user_prompt
from app.schemas import Bar, IndicatorSet, SymbolMarket


def test_catalog_groups(tmp_path, monkeypatch):
    from app import sources

    monkeypatch.setattr(sources, "CATALOG", tmp_path / "data_sources.json")
    monkeypatch.setattr(sources, "LEGACY", tmp_path / "news_sources.json")
    (tmp_path / "news_sources.json").write_text(
        '[{"id":"coindesk","name":"CoinDesk","url":"https://x","kind":"rss","enabled":true,"builtin":true}]',
        encoding="utf-8",
    )
    rows = sources.load_catalog()
    ids = {r["id"] for r in rows}
    groups = {r["group"] for r in rows}
    assert "coindesk" in ids
    assert "aux_fng" in ids
    assert "factor_rsi" in ids
    assert groups >= {"news", "factor", "aux"}
    news = sources.enabled_sources("news")
    assert all((s.get("group") or "news") == "news" for s in news)
    assert "factor_rsi" in sources.enabled_ids("factor")
    sources.set_enabled("factor_rsi", False)
    assert "factor_rsi" not in sources.enabled_ids("factor")


def test_prompt_has_brief():
    text = build_user_prompt(
        now_iso="2026-01-01T00:00:00Z",
        cycle=1,
        network="testnet",
        account_text="equity=1",
        positions_text="",
        brief_text="- [playbook] 开多：站上 148.6",
        market_text="BTC mark=1",
        news_text="- CoinDesk [BTCUSDT] hello",
        closed_text="",
    )
    assert "\nBRIEF\n" in text
    assert "148.6" in text
    assert "NEWS" in text
    assert text.find("\nNEWS\n") < text.find("\nBRIEF\n")
    assert text.find("\nNEWS\n") < text.find("\nMARKET\n")
    assert "Prefer hold" not in text


def test_fmt_skips_disabled_rsi(monkeypatch):
    from app import market

    monkeypatch.setattr(market, "_enabled_factors", lambda: {"factor_macd", "factor_ema20"})
    bar = Bar(open=1, high=2, low=0.5, close=1.5, volume=1, open_time=0)
    sm = SymbolMarket(
        symbol="BTCUSDT",
        mark=100,
        index=99.9,
        funding=0.0001,
        oi=1,
        long_short=1.1,
        by_interval={
            "15m": IndicatorSet(ema20=1, ema50=2, rsi=70, macd_hist=0.1, atr=1, bar=bar),
            "1h": IndicatorSet(ema20=1, ema50=2, rsi=70, macd_hist=0.1, atr=1, bar=bar),
            "4h": IndicatorSet(ema20=1, ema50=2, rsi=70, macd_hist=0.1, atr=1, bar=bar),
        },
        closes_15m=[1, 2],
    )
    text = fmt_market_block({"BTCUSDT": sm})
    assert "RSI=" not in text
    assert "MACD_h=" in text
    assert "EMA20=" in text
    assert "EMA50=" not in text
    assert "funding=" not in text
    assert "RSI7=" not in text


def test_market_orders_by_interest(monkeypatch):
    from app import market

    monkeypatch.setattr(market, "active_symbols", lambda: ("BTCUSDT", "SOLUSDT"))
    monkeypatch.setattr(market, "_enabled_factors", lambda: {"factor_rsi", "factor_funding"})
    bar = Bar(open=1, high=2, low=0.5, close=1.5, volume=1, open_time=0)

    def mk(sym: str, rsi: float, funding: float) -> SymbolMarket:
        ind = IndicatorSet(rsi=rsi, ema20=1, macd_hist=0, atr=1, bar=bar)
        return SymbolMarket(
            symbol=sym,
            mark=1,
            funding=funding,
            by_interval={"15m": ind, "1h": ind, "4h": ind},
        )

    text = fmt_market_block(
        {
            "BTCUSDT": mk("BTCUSDT", 51, 0.00005),
            "SOLUSDT": mk("SOLUSDT", 82, 0.0009),
        }
    )
    assert text.index("SOLUSDT") < text.index("BTCUSDT")
    assert "异动" in text


def test_haa_sources_merged(tmp_path, monkeypatch):
    from app import sources

    monkeypatch.setattr(sources, "CATALOG", tmp_path / "data_sources.json")
    monkeypatch.setattr(sources, "LEGACY", tmp_path / "news_sources.json")
    rows = sources.load_catalog()
    ids = {r["id"] for r in rows}
    panews = next(r for r in rows if r["id"] == "panews")
    assert panews["url"] == "https://www.panewslab.com/rss.xml"
    assert panews["enabled"] is True
    assert "crypto_news" in ids
    assert "bitcoin_com" in ids
    assert "coinjournal" in ids
    assert "wu_blockchain" in ids
    assert "wallstreetcn" in ids
    assert "factor_boll_pctb" in ids
    assert "factor_stoch" in ids
    assert "ydxw.xml" not in panews["url"]
    assert sources.enabled_ids("news")


def test_repair_dead_panews(tmp_path, monkeypatch):
    from app import sources

    monkeypatch.setattr(sources, "CATALOG", tmp_path / "data_sources.json")
    monkeypatch.setattr(sources, "LEGACY", tmp_path / "news_sources.json")
    (tmp_path / "data_sources.json").write_text(
        json.dumps(
            [
                {
                    "id": "panews",
                    "name": "PANews",
                    "url": "https://www.panewslab.com/zh/rss/ydxw.xml",
                    "kind": "rss",
                    "group": "news",
                    "enabled": False,
                    "builtin": True,
                    "last_ok": False,
                    "last_error": "404",
                },
                {
                    "id": "custom_dead",
                    "name": "Odaily dead",
                    "url": "https://www.odaily.news/rss/news",
                    "kind": "rss",
                    "group": "news",
                    "enabled": True,
                    "builtin": False,
                },
            ]
        ),
        encoding="utf-8",
    )
    rows = sources.load_catalog()
    panews = next(r for r in rows if r["id"] == "panews")
    assert panews["url"] == "https://www.panewslab.com/rss.xml"
    assert panews["enabled"] is True
    assert all(r.get("id") != "custom_dead" for r in rows)


def test_fmt_has_extra_15m(monkeypatch):
    from app import market

    monkeypatch.setattr(market, "_enabled_factors", lambda: {"factor_rsi7", "factor_stoch", "factor_boll_pctb"})
    bar = Bar(open=1, high=2, low=0.5, close=1.5, volume=1, open_time=0)
    sm = SymbolMarket(
        symbol="BTCUSDT",
        mark=100,
        index=99.9,
        funding=0.0001,
        oi=1,
        long_short=1.1,
        by_interval={
            "15m": IndicatorSet(rsi7=22, stoch_k=18, boll_pctb=0.1, bar=bar),
            "1h": IndicatorSet(rsi7=22, stoch_k=18, boll_pctb=0.1, bar=bar),
        },
        closes_15m=[1, 2],
    )
    text = fmt_market_block({"BTCUSDT": sm})
    assert "RSI7=22" in text
    assert "STOCH=18" in text
    assert "%B=0.1" in text
    assert text.count("RSI7=") == 1
    assert "closes15m" not in text


def test_fmt_omits_closes_and_compact_is_smaller(monkeypatch):
    from app import market

    monkeypatch.setattr(market, "active_symbols", lambda: ("BTCUSDT", "SOLUSDT"))
    monkeypatch.setattr(
        market,
        "_enabled_factors",
        lambda: {"factor_rsi", "factor_rsi7", "factor_funding", "factor_oi"},
    )
    bar = Bar(open=1, high=2, low=0.5, close=1.5, volume=1, open_time=0)
    ind = IndicatorSet(rsi=70, rsi7=80, ema20=1, atr=1, bar=bar)

    def mk(sym: str) -> SymbolMarket:
        return SymbolMarket(
            symbol=sym,
            mark=1,
            funding=0.0001,
            oi=9,
            by_interval={"15m": ind, "1h": ind, "4h": ind},
            closes_15m=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
        )

    markets = {"BTCUSDT": mk("BTCUSDT"), "SOLUSDT": mk("SOLUSDT")}
    full = fmt_market_block(markets)
    compact = fmt_market_block(markets, compact=True)
    assert "closes15m" not in full
    assert "closes15m" not in compact
    assert "RSI7=" in full
    assert "RSI7=" not in compact
    assert "OI=" in full
    assert "OI=" not in compact
    assert len(compact) < len(full)
