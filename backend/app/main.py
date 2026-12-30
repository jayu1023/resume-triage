from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout

from . import api, db
from .config import settings


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.pool.open(wait=True, timeout=30)
    db.init_schema()
    yield
    db.pool.close()


class LimitBody:
    """Refuse oversized uploads from the header, before any of the body is written to disk."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] in ("POST", "PUT", "PATCH"):
            headers = dict(scope["headers"])
            length = headers.get(b"content-length", b"")
            if b"transfer-encoding" in headers:
                await JSONResponse({"detail": "Content-Length required"}, 411)(scope, receive, send)
                return
            if length.isdigit() and int(length) > settings.max_request_bytes:
                await JSONResponse({"detail": "Upload is too large"}, 413)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app = FastAPI(title="Resume Triage", lifespan=lifespan)
app.add_middleware(LimitBody)
app.include_router(api.router)


@app.get("/api/health")
def health() -> dict[str, str]:
    try:
        with db.pool.connection(timeout=2) as conn:
            conn.execute("SELECT 1 FROM applications LIMIT 1")
    except (psycopg.Error, PoolTimeout):
        raise HTTPException(503, "database unavailable") from None
    return {"status": "ok", "database": "ok"}
