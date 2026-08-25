"""逐币论点门控。"""

from app.book import parse_book, reject_opens_without_book
from app.config import normalize_context_tokens
from app.schemas import Action


def test_normalize_context_tokens():
    assert normalize_context_tokens(500000) == 500000
    assert normalize_context_tokens("128000") == 128000
    assert normalize_context_tokens(900000) == 1000000
    assert normalize_context_tokens(0) == 500000
    assert normalize_context_tokens("nope") == 500000


def test_reject_open_without_book():
    act = Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, stop_loss=90)
    keep, rejected = reject_opens_without_book([act], [])
    assert keep == []
    assert rejected[0]["reason"] == "缺少该币逐币论点"


def test_reject_open_wrong_stance():
    act = Action(type="open", symbol="BTCUSDT", side="long", size_pct=5, stop_loss=90)
    book = parse_book([{"symbol": "BTCUSDT", "stance": "skip", "why": "超买没有回踩", "trigger": "站上100"}])
    keep, rejected = reject_opens_without_book([act], book)
    assert keep == []
    assert "不一致" in rejected[0]["reason"]


def test_allow_open_with_matching_book():
    act = Action(type="open", symbol="SOLUSDT", side="short", size_pct=8, stop_loss=131)
    book = parse_book(
        [
            {
                "symbol": "SOLUSDT",
                "stance": "open_short",
                "why": "15m收破128.4且1h转负",
                "trigger": "15m收盘跌破128.4",
                "invalidation": "收回131",
            }
        ]
    )
    keep, rejected = reject_opens_without_book([act], book)
    assert rejected == []
    assert keep[0].symbol == "SOLUSDT"
    assert "15m" in (keep[0].thesis or "")
    assert keep[0].invalidation == "收回131"


def test_close_does_not_need_book():
    act = Action(type="close", symbol="ZECUSDT")
    keep, rejected = reject_opens_without_book([act], [])
    assert keep == [act]
    assert rejected == []
