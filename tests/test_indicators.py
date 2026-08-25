"""指标数学。"""

from app.market import bollinger, ema, roc, rsi, sma, stoch_k, vol_ratio


def test_ema_flat():
    v = ema([1, 1, 1, 1], 3)
    assert v[-1] == 1


def test_rsi_uptrend():
    vals = list(range(1, 30))
    r = rsi(vals, 14)
    assert r is not None and r > 70


def test_sma20():
    vals = list(range(1, 21))
    assert sma(vals, 20) == 10.5


def test_roc10():
    vals = [10.0] * 10 + [11.0]
    assert roc(vals, 10) == 10.0


def test_stoch_and_boll():
    highs = [i + 1 for i in range(20)]
    lows = [float(i) for i in range(20)]
    closes = [i + 0.5 for i in range(20)]
    k = stoch_k(highs, lows, closes, 14)
    assert k is not None and 0 <= k <= 100
    width, pctb = bollinger([10.0] * 20)
    assert width == 0
    assert pctb == 0.5


def test_vol_ratio():
    vols = [1.0] * 19 + [2.0]
    assert abs((vol_ratio(vols, 20) or 0) - (2.0 / (21.0 / 20))) < 1e-9
