"""Archon AI BusinessOS API. Run with: uv run uvicorn main:app --reload

Each department mounts its router here; the Finance & Tax department lives in archon/finance.
"""

import secrets
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from archon.core import db
from archon.core.config import get_settings
from archon.finance.api import router as finance_router
from archon.finance.errors import FinanceError
from archon.marketing.api import router as marketing_router
from archon.marketing.errors import MarketingError


def require_api_key(x_api_key: str | None = Header(None)) -> None:
    expected = get_settings().api_key
    if expected and not (x_api_key and secrets.compare_digest(x_api_key, expected)):
        raise HTTPException(401, "Missing or invalid X-API-Key")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.ensure_configured()
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Archon AI BusinessOS", version="0.1.0", lifespan=lifespan)

    @app.exception_handler(FinanceError)
    async def finance_error(_request: Request, exc: FinanceError):
        return JSONResponse({"error": type(exc).__name__, "detail": str(exc)}, status_code=exc.status_code)

    @app.exception_handler(MarketingError)
    async def marketing_error(_request: Request, exc: MarketingError):
        return JSONResponse({"error": type(exc).__name__, "detail": str(exc)}, status_code=exc.status_code)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    app.include_router(finance_router, dependencies=[Depends(require_api_key)])
    app.include_router(marketing_router, dependencies=[Depends(require_api_key)])
    return app


app = create_app()
