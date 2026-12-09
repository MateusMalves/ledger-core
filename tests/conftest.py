from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.db import Base, get_db
from app.main import create_app


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    Base.metadata.drop_all(engine)


@pytest.fixture()
def auth_headers() -> dict:
    return {"X-API-Key": settings.api_key}


@pytest.fixture()
def accounts(client, auth_headers) -> dict:
    """Standard chart: cash, revenue, rent expense and accounts payable."""
    created = {}
    for code, name, type_ in [
        ("1000", "Cash", "asset"),
        ("2000", "Accounts payable", "liability"),
        ("4000", "Revenue", "income"),
        ("5000", "Rent expense", "expense"),
    ]:
        resp = client.post(
            "/accounts",
            headers=auth_headers,
            json={"code": code, "name": name, "type": type_},
        )
        assert resp.status_code == 201, resp.text
        created[code] = resp.json()["id"]
    return created


def balanced_entry(account_ids: dict, *, amount: int = 10_000, debit: str = "1000",
                   credit: str = "4000", entry_date: str = "2026-12-01",
                   memo: str = "Sale"):
    return {
        "memo": memo,
        "entry_date": entry_date,
        "lines": [
            {"account_id": account_ids[debit], "debit_cents": amount},
            {"account_id": account_ids[credit], "credit_cents": amount},
        ],
    }
