import os
import shutil

import pytest

os.environ["DATABASE_URL"] = (
    "postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev_test"
)
os.environ["HOLD_MINUTES"] = "5"
os.environ["OFFLINE_DATA_DIR"] = "/tmp/ccdev_offline_test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    Performance,
    PriceZone,
    SeatPrice,
    VenueSeat,
)

test_engine = create_engine(
    "postgresql+psycopg://ccdev:ccdev@127.0.0.1:5432/ccdev_test",
    future=True,
)
TestSession = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def db():
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    session = TestSession()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(db):
    def _get_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def build_venue(db, rows=("A", "B", "C"), cols=8, aisle_cols=(3, 7),
                blocked=(("B", 8),)):
    """构造每排 8 座、双过道、可带禁售的场馆及一个 VIP 价区场次。"""
    vip = PriceZone(code="VIP", name="贵宾区", price_cents=8800, color="#d97706")
    db.add(vip)
    db.flush()
    seats = {}
    for r_idx, row in enumerate(rows):
        for col in range(1, cols + 1):
            s = VenueSeat(
                row_label=row,
                col_no=col,
                aisle_before=col in aisle_cols,
                blocked=(row, col) in blocked,
                seat_identity=(r_idx + 1) * 100 + col,
            )
            seats[(row, col)] = s
            db.add(s)
    db.flush()
    from datetime import datetime, timezone

    perf = Performance(
        title="测试场", show_time=datetime(2026, 12, 5, tzinfo=timezone.utc)
    )
    db.add(perf)
    db.flush()
    for s in seats.values():
        db.add(SeatPrice(performance_id=perf.id, seat_id=s.id, zone_id=vip.id))
    db.commit()
    return perf, seats, vip


@pytest.fixture()
def venue(db):
    return build_venue(db)


@pytest.fixture(autouse=True)
def reset_offline_stores():
    """每个用例独立的终端本地库，避免 SQLite 数据与签发密钥串扰。"""
    from app.config import OFFLINE_DATA_DIR
    from app.offline import terminal_store

    shutil.rmtree(OFFLINE_DATA_DIR, ignore_errors=True)
    terminal_store.reset_all_stores()
    yield
    terminal_store.reset_all_stores()
    shutil.rmtree(OFFLINE_DATA_DIR, ignore_errors=True)
