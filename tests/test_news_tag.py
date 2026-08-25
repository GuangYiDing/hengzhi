"""新闻打标。"""

from app.news import _parse_wscn, inject_text, tag_symbols


def test_btc_cn():
    assert "BTCUSDT" in tag_symbols("比特币 ETF 获批")


def test_btc_alias():
    assert "BTCUSDT" in tag_symbols("大饼跌破支撑")


def test_eth():
    assert "ETHUSDT" in tag_symbols("Ethereum upgrade")


def test_ai_coins():
    assert "HYPEUSDT" in tag_symbols("Hyperliquid HYPE funding")
    assert "SUIUSDT" in tag_symbols("Sui network outage")
    assert "ENAUSDT" in tag_symbols("Ethena ENA unlock")


def test_none():
    assert tag_symbols("hello world") == []


def test_wscn_keeps_macro_drops_politics():
    payload = {
        "data": {
            "items": [
                {"id": 1, "title": "美联储暗示降息", "content_text": "鲍威尔讲话", "uri": "https://x/1", "display_time": 1},
                {"id": 2, "title": "政协召开主席会议", "content_text": "会议在京召开", "uri": "https://x/2", "display_time": 2},
            ]
        }
    }
    items = _parse_wscn(payload)
    assert len(items) == 1
    assert "美联储" in items[0][1]


def test_inject_tagged_only_skips_untagged():
    from app.db import SessionLocal, ensure_schema
    from app.models import NewsItem, utcnow

    ensure_schema()
    db = SessionLocal()
    try:
        db.query(NewsItem).delete()
        now = utcnow()
        db.add(
            NewsItem(
                source="t",
                external_id="tag-btc",
                title="比特币大涨",
                symbols='["BTCUSDT"]',
                fetched_at=now,
            )
        )
        db.add(
            NewsItem(
                source="t",
                external_id="tag-macro",
                title="宏观无关新闻",
                symbols="[]",
                fetched_at=now,
            )
        )
        db.commit()
        only = inject_text(db, ["BTCUSDT"], ["BTCUSDT"], tagged_only=True)
        all_txt = inject_text(db, ["BTCUSDT"], ["BTCUSDT"], tagged_only=False)
        assert "比特币" in only
        assert "宏观无关" not in only
        assert "宏观无关" in all_txt
    finally:
        db.close()
