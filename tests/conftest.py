"""测试用独立 SQLite，避免把假平仓写进正式库。"""

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app import db as dbmod
from app.config import settings

_TEST_DB = Path(__file__).resolve().parent / ".pytest_aibi.db"
if _TEST_DB.exists():
    _TEST_DB.unlink()
settings.db_path = str(_TEST_DB)
dbmod.engine = create_engine(f"sqlite:///{_TEST_DB}", connect_args={"check_same_thread": False})


@event.listens_for(dbmod.engine, "connect")
def _fk_on(dbapi_conn, _):
    """测试库也开外键。"""
    dbapi_conn.execute("PRAGMA foreign_keys=ON")


dbmod.SessionLocal = sessionmaker(bind=dbmod.engine, autoflush=False, autocommit=False)
