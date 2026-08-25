"""无调度的 HTTP 壳：只给页面核验，不会开机补跑交易。"""

from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.auth import auth_router, require_owner
from app.routers import public_router, router

DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


def make_ui_app() -> FastAPI:
    """游客页 + 管理台静态壳，不挂 lifespan。"""
    app = FastAPI(title="hengzhi-ui", docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(auth_router, prefix="/api")
    app.include_router(public_router, prefix="/api")
    app.include_router(router, prefix="/api", dependencies=[Depends(require_owner)])
    index = DIST / "index.html"
    if index.exists():

        @app.get("/desk")
        @app.get("/view")
        def spa_pages():
            """前端路由。"""
            return FileResponse(index)

        app.mount("/", StaticFiles(directory=str(DIST), html=True), name="ui")
    return app
