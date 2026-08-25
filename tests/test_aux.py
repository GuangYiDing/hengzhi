"""辅助决策数据格式化与注入。"""

from app.aux import format_fng, format_global_mcap, inject_text


def test_format_fng():
    text, meta = format_fng(
        {
            "data": [
                {"value": "28", "value_classification": "Fear"},
                {"value": "40", "value_classification": "Neutral"},
            ]
        }
    )
    assert "28" in text
    assert "恐慌" in text
    assert meta["value"] == 28.0


def test_format_mcap():
    text, meta = format_global_mcap(
        {
            "data": {
                "market_cap_percentage": {"btc": 54.2, "usdt": 4.1},
                "market_cap_change_percentage_24h_usd": -1.25,
            }
        }
    )
    assert "BTC.D=54.20%" in text
    assert "USDT.D=4.10%" in text
    assert meta["btc_d"] == 54.2


def test_inject_text(monkeypatch):
    from app import aux

    monkeypatch.setattr(
        aux,
        "snapshot",
        lambda enabled_only=True: {
            "items": [
                {"ok": True, "name": "恐慌贪婪指数", "text": "28（恐慌）"},
                {"ok": False, "name": "主动买卖比", "error": "超时"},
            ]
        },
    )
    text = inject_text()
    assert "恐慌贪婪指数: 28（恐慌）" in text
    assert "主动买卖比: 失败 超时" in text
