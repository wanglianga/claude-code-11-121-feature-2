from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .database import Base, engine, SessionLocal
from .routers import checkin, clock, catalog, offline, orders, payments


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    # 预置东门/西门两个入口终端（幂等）
    from .offline import service as off_service

    db = SessionLocal()
    try:
        off_service.ensure_terminals(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="小剧场票务系统 API",
    version="1.1.0",
    description="留座、支付模拟器、检票与离线票包一体化（不接真实票款）",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(catalog.router)
app.include_router(orders.router)
app.include_router(payments.router)
app.include_router(checkin.router)
app.include_router(offline.router)
app.include_router(clock.router)


@app.get("/")
def root():
    return {"app": "theater-ticketing", "docs": "/docs"}


@app.get("/health")
def health():
    return {"status": "ok"}
