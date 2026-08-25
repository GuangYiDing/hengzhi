"""简报与剧本结晶。"""

from app.brief import build_brief, build_session, save_playbooks
from app.db import SessionLocal, ensure_schema
from app.engine import get_or_create_trader
from app.memory import crystallize_lesson, list_all
from app.models import AuxSnap, Decision, Memory, Position
from app.prompts import SYSTEM_PROMPT, build_user_prompt
from app.schemas import Action, AccountSnapshot


def setup_module():
    """建表。"""
    ensure_schema()


def test_system_prompt_allows_probe():
    assert "加仓" in SYSTEM_PROMPT
    assert "本金" in SYSTEM_PROMPT
    assert "止损" in SYSTEM_PROMPT
    assert "只缩小" in SYSTEM_PROMPT or "不放大" in SYSTEM_PROMPT
    assert "不能调用工具" in SYSTEM_PROMPT
    assert "同币" in SYSTEM_PROMPT or "加仓" in SYSTEM_PROMPT
    assert "本轮计划" in SYSTEM_PROMPT
    assert "未成交" in SYSTEM_PROMPT
    assert "不要因为 BTC" in SYSTEM_PROMPT
    assert "其他币" in SYSTEM_PROMPT
    assert "77200" not in SYSTEM_PROMPT
    assert "SOLUSDT" in SYSTEM_PROMPT
    assert "同轮" in SYSTEM_PROMPT
    assert "8bps" in SYSTEM_PROMPT
    assert "新闻" in SYSTEM_PROMPT or "NEWS" in SYSTEM_PROMPT
    assert "Prefer hold" not in SYSTEM_PROMPT
    assert "regime" not in SYSTEM_PROMPT
    assert "每轮最多 2" not in SYSTEM_PROMPT
    assert "不设 12" in SYSTEM_PROMPT or "一次加多个" in SYSTEM_PROMPT
    assert "空仓不是美德" not in SYSTEM_PROMPT
    assert "每个币" in SYSTEM_PROMPT
    assert "book" in SYSTEM_PROMPT
    assert "SESSION" in SYSTEM_PROMPT
    assert "NEW" in SYSTEM_PROMPT
    assert "KNOWN" in SYSTEM_PROMPT
    assert "复述" in SYSTEM_PROMPT
    assert "空仓令" in SYSTEM_PROMPT
    assert "永久禁开" in SYSTEM_PROMPT
    assert "改得更严" in SYSTEM_PROMPT
    assert "空仓不是默认" in SYSTEM_PROMPT
    assert "现价开" in SYSTEM_PROMPT
    assert "过远" in SYSTEM_PROMPT
    assert "trigger" in SYSTEM_PROMPT
    assert "子代理" not in SYSTEM_PROMPT
    assert '"type":"open"' in SYSTEM_PROMPT
    assert '"side":"short"' in SYSTEM_PROMPT
    assert "全开多" in SYSTEM_PROMPT
    assert "仓内保护" in SYSTEM_PROMPT
    assert "equity_target" in SYSTEM_PROMPT
    assert "必须写止盈" in SYSTEM_PROMPT
    assert "take_profit\":0" not in SYSTEM_PROMPT
    assert "不写止盈则不代填" not in SYSTEM_PROMPT


def test_save_playbook_from_hold():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.query(Memory).filter(Memory.trader_id == t.id, Memory.kind == "playbook").delete()
    db.commit()
    n = save_playbooks(
        db,
        t.id,
        thought="高位消化",
        actions=[
            Action(
                type="hold",
                symbol="BTCUSDT",
                invalidation="开多：15m收盘站上77200；开空：跌破76650",
            )
        ],
    )
    db.commit()
    assert n == 1
    books = [m for m in list_all(db, t.id) if m.kind == "playbook"]
    assert books
    assert "77200" in books[0].content
    assert books[0].pin == 0
    assert books[0].source == "working"
    snap = AccountSnapshot(cash=1, equity=1, unrealized=0, positions=[])
    text = build_brief(db, t, snap, "test")
    sess = build_session(db, t, snap)
    assert "本轮计划" in sess
    assert "77200" in sess
    assert "本轮计划" not in text
    assert "\n已验证剧本\n" not in text
    assert "BRIEF" in build_user_prompt(
        now_iso="t",
        cycle=1,
        network="testnet",
        account_text="a",
        positions_text="",
        brief_text=text,
        market_text="m",
        news_text="",
        closed_text="",
        session_text=sess,
    )
    assert "SESSION" in build_user_prompt(
        now_iso="t",
        cycle=1,
        network="testnet",
        account_text="a",
        positions_text="",
        brief_text=text,
        market_text="m",
        news_text="",
        closed_text="",
        session_text=sess,
    )
    prompt = build_user_prompt(
        now_iso="t",
        cycle=1,
        network="testnet",
        account_text="a",
        positions_text="",
        brief_text=text,
        market_text="m",
        news_text="",
        closed_text="",
    )
    assert "未成交" in prompt
    assert "不要默认 BTC" in prompt
    assert "大仓" in prompt or "size_pct" in prompt
    assert "本轮扫描" in text
    db.close()


def test_session_keeps_last_book_not_old_thought():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.add(
        Decision(
            trader_id=t.id,
            cycle=66,
            prompt_version="desk-v26",
            user_prompt="NEWS\nNEW\n- 11:00 CoinDesk [BTCUSDT] BTC站上8万\nMARKET\nBTCUSDT mark=81270\n  15m C=81270 RSI=72 MACD_h=-1",
            thought="会话自峰值回撤7.36%、已实现约-290，当日已实现0，贪婪74。新闻是BTC自5月中旬首次站上8万。",
            raw_response="{}",
            book_json='[{"symbol":"BTCUSDT","stance":"skip","why":"15m RSI>70 不宜追多","trigger":"15m收盘跌破77430"}]',
        )
    )
    db.commit()
    sess = build_session(db, t, AccountSnapshot(cash=1, equity=1, unrealized=0, positions=[]))
    assert "上轮论点" in sess
    assert "BTC" in sess
    assert "77430" in sess
    assert "勿重写综述" in sess
    assert "贪婪74" not in sess
    assert "站上8万" not in sess
    assert "上轮全 skip" in sess
    assert "按现价" in sess
    db.close()


def test_session_skips_old_closes():
    from datetime import timedelta

    from app.models import utcnow

    db = SessionLocal()
    t = get_or_create_trader(db)
    db.add(
        Position(
            trader_id=t.id,
            symbol="ETHUSDT",
            side="long",
            qty=1,
            entry_price=1,
            leverage=2,
            status="closed",
            closed_at=utcnow() - timedelta(hours=15),
            realized_pnl=-10,
            exit_reason="model_close",
        )
    )
    db.commit()
    sess = build_session(db, t, AccountSnapshot(cash=1, equity=1, unrealized=0, positions=[]))
    assert "刚平" not in sess
    db.close()


def test_brief_lists_hot_outside():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.add(
        AuxSnap(
            trader_id=t.id,
            feed_id="aux_ticker24",
            name="24h",
            ok=1,
            text="BTC +1%",
            payload='{"BTCUSDT":{"chg":1,"quote_vol":1},"_hot":[{"id":"AVAXUSDT","chg":8.2,"quote_vol":900000000},{"id":"XAUUSDT","chg":0.7,"quote_vol":1.1e9},{"id":"SKHYNIXUSDT","chg":-3.4,"quote_vol":1.2e9}]}',
        )
    )
    db.commit()
    text = build_brief(db, t, AccountSnapshot(cash=1, equity=1, unrealized=0, positions=[]), "test")
    assert "可加" in text
    assert "AVAX" in text
    assert "XAU" not in text
    assert "SKHYNIX" not in text
    db.close()


def test_brief_flags_all_long_book():
    from app.schemas import PositionView

    db = SessionLocal()
    t = get_or_create_trader(db)
    snap = AccountSnapshot(
        cash=1,
        equity=1,
        unrealized=0,
        positions=[
            PositionView(symbol="ETHUSDT", side="long", qty=1, entry=1, leverage=5, margin=1, upnl=0, mark=1),
            PositionView(symbol="BNBUSDT", side="long", qty=1, entry=1, leverage=5, margin=1, upnl=0, mark=1),
        ],
    )
    text = build_brief(db, t, snap, "test")
    assert "持仓方向" in text
    assert "同向多头" in text
    assert "ETH" in text
    db.close()


def test_save_playbook_verified_on_fill():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.query(Memory).filter(Memory.trader_id == t.id, Memory.kind == "playbook").delete()
    db.commit()
    n = save_playbooks(
        db,
        t.id,
        thought="突破试多",
        actions=[
            Action(
                type="open",
                symbol="ETHUSDT",
                side="long",
                size_pct=5,
                stop_loss=1,
                take_profit=2,
                invalidation="跌破1",
                thesis="突破",
            )
        ],
        accepted=[{"action": {"type": "open", "symbol": "ETHUSDT", "size_pct": 1.2, "stop_loss": 1}}],
    )
    db.commit()
    assert n == 1
    books = [m for m in list_all(db, t.id) if m.kind == "playbook"]
    assert len(books) == 1
    assert books[0].source == "verified"
    assert books[0].pin == 1
    assert "已成交" in books[0].content
    assert "1.2" in books[0].content
    assert "勿照抄" in books[0].content
    sess = build_session(db, t, AccountSnapshot(cash=1, equity=1, unrealized=0, positions=[]))
    assert "已验证出场" in sess
    assert "ETHUSDT" in sess or "已成交" in sess
    db.close()


def test_unfilled_open_stays_working():
    db = SessionLocal()
    t = get_or_create_trader(db)
    db.query(Memory).filter(Memory.trader_id == t.id, Memory.kind == "playbook").delete()
    db.commit()
    save_playbooks(
        db,
        t.id,
        thought="想开没过风控",
        actions=[
            Action(
                type="open",
                symbol="SOLUSDT",
                side="short",
                size_pct=4,
                invalidation="15m收盘站上100",
            )
        ],
        accepted=[],
    )
    db.commit()
    books = [m for m in list_all(db, t.id) if m.kind == "playbook"]
    assert books[0].source == "working"
    assert books[0].pin == 0
    assert "未成交" in books[0].content
    db.close()


def test_crystallize_lesson_on_closed_trade():
    db = SessionLocal()
    t = get_or_create_trader(db)
    pos = Position(
        trader_id=t.id,
        symbol="BTCUSDT",
        side="long",
        qty=1,
        entry_price=100,
        leverage=5,
        status="closed",
        exit_price=104,
        exit_reason="take_profit",
        realized_pnl=3.2,
        fees=0.1,
        thesis="突破试探",
        invalidation="跌破98",
    )
    crystallize_lesson(db, t.id, pos, {"grade": "B", "rule": "让利润跑"})
    db.commit()
    lessons = [m for m in list_all(db, t.id) if m.kind == "lesson" and m.symbol == "BTCUSDT"]
    assert lessons
    assert "赚" in lessons[0].content
    verified = [
        m
        for m in list_all(db, t.id)
        if m.kind == "playbook" and m.source == "verified" and m.symbol == "BTCUSDT"
    ]
    assert verified
    assert verified[0].pin == 1
    db.close()
