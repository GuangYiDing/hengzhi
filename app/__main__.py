"""python -m app：无 reload，适合实盘。改代码请另开开发进程。"""

import uvicorn

from app.config import settings

if __name__ == "__main__":
    if settings.public_bind_blocked():
        raise SystemExit("对外监听必须设置 DESK_PASSWORD。本机请继续用 127.0.0.1，不要把 8000 暴露到公网。")
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )
