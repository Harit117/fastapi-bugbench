import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import select, text

from .cache import get_redis
from .config import settings
from .db import Base, SessionLocal, engine
from .models import User
from .routers import auth, orders, products
from .security import hash_password

log = logging.getLogger("shopapi")


async def _seed_admin() -> None:
    async with SessionLocal() as session:
        existing = (
            await session.execute(select(User).where(User.username == settings.admin_username))
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                User(
                    username=settings.admin_username,
                    password_hash=hash_password(settings.admin_password),
                    is_admin=True,
                )
            )
            await session.commit()
            log.info("seeded admin user %s", settings.admin_username)


_STARTUP_LOCK_ID = 727_001  # pg advisory lock: several workers start at once


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.connect() as lock_conn:
        await lock_conn.execute(text("SELECT pg_advisory_lock(:id)"), {"id": _STARTUP_LOCK_ID})
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            await _seed_admin()
        finally:
            await lock_conn.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": _STARTUP_LOCK_ID})
    yield
    await engine.dispose()


app = FastAPI(title="ShopAPI", version="1.0.0", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(products.router)
app.include_router(orders.router)


@app.get("/health/live", tags=["health"])
async def live():
    return {"status": "ok"}


@app.get("/health/ready", tags=["health"])
async def ready():
    checks = {}
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["database"] = f"error: {exc}"
    try:
        await get_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"error: {exc}"
    healthy = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if healthy else "degraded", "checks": checks},
                        status_code=200 if healthy else 503)
