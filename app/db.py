"""SQLite 连接。交易资金不在这里算，这里只存证据链。"""

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import settings

engine = create_engine(
    f"sqlite:///{settings.db_path}",
    connect_args={"check_same_thread": False, "timeout": 30},
)


@event.listens_for(engine, "connect")
def _fk_on(dbapi_conn, _):
    """打开外键；忙等避免决策长推理时看板把库锁死。"""
    dbapi_conn.execute("PRAGMA foreign_keys=ON")
    dbapi_conn.execute("PRAGMA busy_timeout=30000")


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    """ORM 基类。"""


def _add_col(conn, table: str, name: str, ddl: str) -> None:
    """已有表补一列。"""
    names = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()}
    if names and name not in names:
        conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def ensure_schema() -> None:
    """建表，并给已有 SQLite 补列（create_all 不会 ALTER）。"""
    from app import models as _models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        _add_col(conn, "factor_snaps", "extra", "TEXT")
        _add_col(conn, "traders", "peak_equity", "FLOAT")
        _add_col(conn, "traders", "circuit_reason", "TEXT")
        _add_col(conn, "traders", "circuit_at", "DATETIME")
        _add_col(conn, "traders", "stop_reason", "TEXT")
        _add_col(conn, "traders", "running_since", "DATETIME")
        _add_col(conn, "traders", "predicting", "INTEGER DEFAULT 0")
        _add_col(conn, "traders", "predicting_since", "DATETIME")
        _add_col(conn, "traders", "venue_fp", "VARCHAR(32)")
        _add_col(conn, "traders", "account_since", "DATETIME")
        _add_col(conn, "decisions", "kind", "VARCHAR(16) DEFAULT 'trade'")
        _add_col(conn, "decisions", "book_json", "TEXT")
        _add_col(conn, "fills", "client_order_id", "VARCHAR(36)")
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_factor_trader_sym_id ON factor_snaps (trader_id, symbol, id)"
        )
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_aux_trader_feed_id ON aux_snaps (trader_id, feed_id, id)"
        )
        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_equity_trader_ts ON equity_snaps (trader_id, ts)"
        )


def get_db():
    """FastAPI 依赖：请求级会话。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
