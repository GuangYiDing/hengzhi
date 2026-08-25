"""测试网 / 正式网密钥分开，开关不互相覆盖。"""

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.auth import auth_router, require_owner
from app.binance_client import BinanceClient, BinanceError
from app.config import Settings, settings
from app.db import ensure_schema
from app.routers import _migrate_env_keys, public_router, router


def setup_module():
    """建表。"""
    ensure_schema()


def test_legacy_key_moves_to_current_network():
    s = Settings(
        binance_network="testnet",
        binance_api_key="LEGACYK",
        binance_api_secret="LEGACYS",
        binance_testnet_api_key="",
        binance_testnet_api_secret="",
        binance_mainnet_api_key="",
        binance_mainnet_api_secret="",
    )
    assert s.binance_testnet_api_key == "LEGACYK"
    assert s.active_api_key == "LEGACYK"
    assert s.binance_mainnet_api_key == ""


def test_split_keys_not_overwritten_by_legacy():
    s = Settings(
        binance_network="testnet",
        binance_api_key="OLD",
        binance_api_secret="OLDS",
        binance_testnet_api_key="NEW",
        binance_testnet_api_secret="NEWS",
        binance_mainnet_api_key="MAIN",
        binance_mainnet_api_secret="MAINS",
    )
    assert s.binance_testnet_api_key == "NEW"
    assert s.binance_mainnet_api_key == "MAIN"
    assert s.active_api_key == "NEW"


def test_mainnet_uses_mainnet_keys_only():
    s = Settings(
        binance_network="mainnet",
        i_understand_mainnet="yes",
        binance_testnet_api_key="TKEY",
        binance_testnet_api_secret="TSEC",
        binance_mainnet_api_key="MKEY",
        binance_mainnet_api_secret="MSEC",
        binance_api_key="OLD",
        binance_api_secret="OLDS",
    )
    assert s.active_api_key == "MKEY"
    assert s.active_api_secret == "MSEC"


def test_migrate_env_does_not_copy_into_filled_slot():
    kv = {
        "BINANCE_NETWORK": "testnet",
        "BINANCE_API_KEY": "OLD",
        "BINANCE_API_SECRET": "OLDS",
        "BINANCE_TESTNET_API_KEY": "KEEP",
        "BINANCE_TESTNET_API_SECRET": "KEEPS",
    }
    _migrate_env_keys(kv)
    assert kv["BINANCE_TESTNET_API_KEY"] == "KEEP"


def test_migrate_env_fills_empty_current_network():
    kv = {
        "BINANCE_NETWORK": "testnet",
        "BINANCE_API_KEY": "OLD",
        "BINANCE_API_SECRET": "OLDS",
    }
    _migrate_env_keys(kv)
    assert kv["BINANCE_TESTNET_API_KEY"] == "OLD"
    assert "BINANCE_MAINNET_API_KEY" not in kv


def test_switch_mainnet_requires_its_own_keys(monkeypatch):
    monkeypatch.setattr(settings, "desk_password", "")
    monkeypatch.setattr(settings, "binance_mainnet_api_key", "")
    monkeypatch.setattr(settings, "binance_mainnet_api_secret", "")
    monkeypatch.setattr("app.routers._write_env", lambda _u: None)
    app = FastAPI()
    app.include_router(auth_router, prefix="/api")
    app.include_router(public_router, prefix="/api")
    app.include_router(router, prefix="/api", dependencies=[Depends(require_owner)])
    c = TestClient(app)
    r = c.post("/api/network", json={"network": "mainnet", "i_understand_mainnet": "yes"})
    assert r.status_code == 409
    assert "正式网" in r.json()["detail"]


def test_mainnet_trade_still_blocked_without_unlock(monkeypatch):
    monkeypatch.setattr(settings, "binance_network", "mainnet")
    monkeypatch.setattr(settings, "i_understand_mainnet", "no")
    c = BinanceClient(api_key="k", api_secret="s", base="https://fapi.binance.com")
    try:
        c.signed("GET", "/fapi/v2/account")
        raise AssertionError("应当拦截")
    except BinanceError as exc:
        assert "未解锁" in str(exc)


def test_allow_mainnet_for_key_probe(monkeypatch):
    monkeypatch.setattr(settings, "binance_network", "testnet")
    monkeypatch.setattr(settings, "i_understand_mainnet", "no")
    c = BinanceClient(
        api_key="k",
        api_secret="s",
        base="https://fapi.binance.com",
        allow_mainnet=True,
    )
    assert c.allow_mainnet is True
