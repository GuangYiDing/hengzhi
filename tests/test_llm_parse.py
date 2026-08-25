"""模型 JSON 解析与推理等级。"""

from app.llm import LLMError, effort_timeout, normalize_effort, parse_output


def test_parse_plain():
    o = parse_output('{"thought":"观望","actions":[{"type":"hold"}]}')
    assert o.thought == "观望"
    assert o.actions[0].type == "hold"


def test_parse_embedded():
    o = parse_output('废话 {"thought":"x","actions":[{"type":"open","symbol":"BTCUSDT","side":"long","size_pct":5,"thesis":"t","bear_case":"b"}]} 尾')
    assert o.actions[0].symbol == "BTCUSDT"


def test_parse_probe():
    o = parse_output('{"thought":"组合","actions":[{"type":"close","symbol":"ZECUSDT"}],"probe":["sol","ETHUSDT"]}')
    assert o.probe == ["SOLUSDT", "ETHUSDT"]
    assert o.actions[0].type == "close"


def test_parse_book():
    o = parse_output(
        '{"thought":"空仓","book":[{"symbol":"btc","stance":"skip","why":"超买没有回踩","trigger":"","invalidation":""},'
        '{"symbol":"SOLUSDT","stance":"open_short","why":"15m破位","trigger":"跌破128","invalidation":"收回131"}],'
        '"actions":[{"type":"open","symbol":"SOLUSDT","side":"short","size_pct":8}]}'
    )
    assert o.thought == "空仓"
    assert {b.symbol for b in o.book} == {"BTCUSDT", "SOLUSDT"}
    assert o.book[0].stance == "skip"
    assert o.book[1].stance == "open_short"


def test_parse_keeps_open_and_close():
    o = parse_output(
        '{"thought":"平 ZEC 开 SOL 空","actions":[{"type":"close","symbol":"ZECUSDT"},{"type":"open","symbol":"SOLUSDT","side":"short","size_pct":12}]}'
    )
    types = {(a.symbol, a.type, a.side) for a in o.actions}
    assert ("ZECUSDT", "close", None) in types
    assert ("SOLUSDT", "open", "short") in types


def test_parse_fail():
    try:
        parse_output("not json")
        assert False
    except LLMError:
        pass


def test_is_transient_connection():
    from app.llm import format_llm_fail, is_transient

    assert is_transient(Exception("Connection error."))
    assert is_transient(Exception("Request timed out"))
    assert is_transient(Exception("Error 429 rate limit"))
    assert is_transient(Exception("Error code: 503 - {'error': {'message': 'Service temporarily unavailable'}}"))
    assert not is_transient(Exception("invalid api key"))

    class StatusExc(Exception):
        status_code = 503

    assert is_transient(StatusExc("nope"))
    msg = format_llm_fail(Exception("Error code: 503 - Service temporarily unavailable"))
    assert "503" in msg
    fat = format_llm_fail(Exception("context_length_exceeded: too many tokens"))
    assert "提示词过长" in fat
    conn = format_llm_fail(Exception("Connection error."))
    assert "密钥" in conn
    assert "超长" in conn


class DummyHttp:
    def close(self):
        return None


def test_complete_retries_connection(monkeypatch):
    from app import llm as mod

    class R:
        output_text = '{"thought":"ok","actions":[]}'

    n = {"i": 0}

    class API:
        def create(self, **_k):
            n["i"] += 1
            if n["i"] < 2:
                raise RuntimeError("Connection error.")
            return R()

    class C:
        responses = API()

    monkeypatch.setattr(mod, "_open_client", lambda: (C(), DummyHttp()))
    monkeypatch.setattr(mod, "_RETRY_SLEEP", (0.0, 0.0))
    text, _ms = mod.complete("s", "u")
    assert n["i"] == 2
    assert "ok" in text


def test_complete_503_becomes_chinese(monkeypatch):
    from app import llm as mod

    class API:
        def create(self, **_k):
            raise RuntimeError("Error code: 503 - {'error': {'message': 'Service temporarily unavailable', 'type': 'api_error'}}")

    class C:
        responses = API()

    monkeypatch.setattr(mod, "_open_client", lambda: (C(), DummyHttp()))
    monkeypatch.setattr(mod, "_RETRY_SLEEP", ())
    try:
        mod.complete("s", "u")
        raise AssertionError("应当失败")
    except mod.LLMError as exc:
        assert "503" in str(exc)


def test_complete_uses_fallback_input(monkeypatch):
    from app import llm as mod

    seen: list[str] = []

    class R:
        output_text = '{"thought":"ok","actions":[]}'

    class API:
        def create(self, **k):
            seen.append(k.get("input") or "")
            if len(seen) == 1:
                raise RuntimeError("Connection error.")
            return R()

    class C:
        responses = API()

    monkeypatch.setattr(mod, "_open_client", lambda: (C(), DummyHttp()))
    monkeypatch.setattr(mod, "_RETRY_SLEEP", (0.0,))
    text, _ms = mod.complete("s", "FULL" * 20, fallback_input="SMALL")
    assert "ok" in text
    assert seen[0].startswith("FULL")
    assert seen[1] == "SMALL"


def test_complete_prefers_stream(monkeypatch):
    from app import llm as mod

    class R:
        output_text = '{"thought":"ok","actions":[]}'

    seen = {"stream": 0, "create": 0}

    class Stream:
        def until_done(self):
            return self

        def get_final_response(self):
            return R()

    class Mgr:
        def __enter__(self):
            return Stream()

        def __exit__(self, *_a):
            return False

    class API:
        def stream(self, **_k):
            seen["stream"] += 1
            return Mgr()

        def create(self, **_k):
            seen["create"] += 1
            return R()

    class C:
        responses = API()

    monkeypatch.setattr(mod, "_open_client", lambda: (C(), DummyHttp()))
    monkeypatch.setattr(mod, "_RETRY_SLEEP", ())
    text, _ms = mod.complete("s", "u")
    assert "ok" in text
    assert seen["stream"] == 1
    assert seen["create"] == 0


def test_normalize_effort():
    assert normalize_effort("HIGH") == "high"
    assert normalize_effort("xhigh") == "xhigh"
    assert normalize_effort("extra-high") == "xhigh"
    assert normalize_effort("nope") == "high"
    assert effort_timeout("low") == 90
    assert effort_timeout("high") == 320
    assert effort_timeout("xhigh") == 360
