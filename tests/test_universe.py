"""交易品种：自选、推荐、自由发挥。"""

from app.universe import active_symbols, add_symbol, apply_ai_ops, load_state, normalize, set_mode


def test_core_reason_backfill(tmp_path, monkeypatch):
    from app import universe

    p = tmp_path / "universe.json"
    p.write_text(
        '{"mode":"recommend","max_symbols":12,"pending":[],"symbols":[{"id":"BTCUSDT","name":"BTC","enabled":true,"builtin":true,"source":"user"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(universe, "CATALOG", p)
    st = universe.load_state()
    btc = next(s for s in st["symbols"] if s["id"] == "BTCUSDT")
    assert btc.get("reason")
    assert btc["source"] == "builtin"


def test_normalize():
    assert normalize("ada") == "ADAUSDT"
    assert normalize("ADA-USDT") == "ADAUSDT"
    assert normalize("") == ""


def test_locked_ignores_ai(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "listed_perps", lambda: {"BTCUSDT", "ETHUSDT", "AVAXUSDT"})
    monkeypatch.setattr(universe, "verify_perp", lambda s: universe.normalize(s) in {"BTCUSDT", "ETHUSDT", "AVAXUSDT"})
    set_mode("locked")
    out = apply_ai_ops([{"op": "add", "symbol": "AVAX", "reason": "放量"}])
    assert out and out[0]["op"] == "ignored"
    assert "AVAXUSDT" not in active_symbols()


def test_recommend_pending(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "verify_perp", lambda s: universe.normalize(s) in {"BTCUSDT", "ETHUSDT", "AVAXUSDT"} | set(universe.CORE[i]["id"] for i in range(6)))
    set_mode("recommend")
    out = apply_ai_ops([{"op": "suggest", "symbol": "AVAXUSDT", "reason": "突破"}])
    assert out[0]["op"] == "pending"
    st = load_state()
    assert any(p["id"] == "AVAXUSDT" for p in st["pending"])
    assert "AVAXUSDT" not in active_symbols()


def test_free_adds(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "verify_perp", lambda s: True)
    set_mode("free")
    out = apply_ai_ops([{"op": "add", "symbol": "APT", "reason": "新叙事"}])
    assert out[0]["op"] == "add"
    assert "APTUSDT" in active_symbols()


def test_listed_catalog_shape(monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "listed_perps", lambda: {"BTCUSDT", "ETHUSDT"})

    class Dummy:
        def public(self, *a, **k):
            return [
                {"symbol": "BTCUSDT", "priceChangePercent": "1.2", "quoteVolume": "9", "lastPrice": "100"},
                {"symbol": "ETHUSDT", "priceChangePercent": "-0.3", "quoteVolume": "3", "lastPrice": "10"},
            ]

    monkeypatch.setattr("app.binance_client.BinanceClient", lambda *a, **k: Dummy())
    rows = universe.listed_catalog()
    assert rows[0]["id"] == "BTCUSDT"
    assert rows[0]["quote_vol"] == 9.0


def test_ai_pick_writes_pending(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "listed_catalog", lambda: [{"id": "AVAXUSDT", "name": "AVAX", "quote_vol": 1}])
    monkeypatch.setattr(universe, "verify_perp", lambda s: universe.normalize(s) == "AVAXUSDT")
    monkeypatch.setattr(
        "app.llm.complete_json",
        lambda *a, **k: {"picks": [{"symbol": "AVAXUSDT", "reason": "放量"}], "note": "ok"},
    )
    r = universe.ai_pick()
    assert r["picks"][0]["id"] == "AVAXUSDT"
    assert any(p["id"] == "AVAXUSDT" for p in r["catalog"]["pending"])


def test_user_add(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "verify_perp", lambda s: True)
    add_symbol("link")
    assert "LINKUSDT" in active_symbols()


def test_add_more_than_twelve(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "verify_perp", lambda s: True)
    set_mode("free")
    for i in range(15):
        add_symbol(f"C{i:02d}")
    assert "C14USDT" in active_symbols()
    assert len(active_symbols()) >= 21


def test_ai_ops_more_than_two(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "verify_perp", lambda s: True)
    set_mode("free")
    out = apply_ai_ops(
        [
            {"op": "add", "symbol": "AAA", "reason": "a"},
            {"op": "add", "symbol": "BBB", "reason": "b"},
            {"op": "add", "symbol": "CCC", "reason": "c"},
        ]
    )
    assert sum(1 for x in out if x["op"] == "add") == 3
    assert "AAUSDT" in active_symbols() or "AAAUSDT" in active_symbols()


def test_user_can_add_gold(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "verify_perp", lambda s: True)
    add_symbol("XAU", source="user")
    assert "XAUUSDT" in active_symbols()


def test_ai_skips_gold(tmp_path, monkeypatch):
    from app import universe

    monkeypatch.setattr(universe, "CATALOG", tmp_path / "universe.json")
    monkeypatch.setattr(universe, "verify_perp", lambda s: True)
    set_mode("free")
    out = apply_ai_ops([{"op": "add", "symbol": "XAUUSDT", "reason": "金"}])
    assert out and out[0]["op"] == "reject"
    assert "XAUUSDT" not in active_symbols()
