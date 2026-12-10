from __future__ import annotations

import os
import threading
import uuid
from datetime import date

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import AccountType, JournalEntry
from app.schemas import LineIn
from app.services import (
    LedgerError,
    create_account,
    create_entry,
    create_period,
    post_entry,
    reverse_entry,
)
from tests.conftest import balanced_entry


def _file_engine(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path}/ledger.db",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(engine)
    return engine


def _chart(session_factory, currency="BRL"):
    db = session_factory()
    try:
        cash = create_account(
            db, code="1000", name="Cash", type_=AccountType.asset,
            currency=currency,
        )
        revenue = create_account(
            db, code="4000", name="Revenue", type_=AccountType.income,
            currency=currency,
        )
        return cash.id, revenue.id
    finally:
        db.close()


def _lines(cash_id, revenue_id, amount=10_000):
    return [
        LineIn(account_id=cash_id, debit_cents=amount),
        LineIn(account_id=revenue_id, credit_cents=amount),
    ]


# --------------------------------------------------------------- 1. currency


def test_mixed_currency_entry_rejected(client, auth_headers, accounts):
    usd_cash = client.post(
        "/accounts",
        headers=auth_headers,
        json={
            "code": "1000", "name": "Cash USD", "type": "asset",
            "currency": "USD",
        },
    ).json()["id"]
    payload = {
        "memo": "FX in disguise",
        "entry_date": "2026-12-01",
        "lines": [
            {"account_id": accounts["1000"], "debit_cents": 10_000},
            {"account_id": usd_cash, "credit_cents": 10_000},
        ],
    }
    resp = client.post("/entries", headers=auth_headers, json=payload)
    assert resp.status_code == 422
    assert "mixes currencies" in resp.json()["detail"]
    assert "BRL" in resp.json()["detail"]
    assert "USD" in resp.json()["detail"]


def test_single_currency_usd_entry_ok(client, auth_headers):
    ids = {}
    for code, name, type_ in [
        ("1000", "Cash USD", "asset"),
        ("4000", "Revenue USD", "income"),
    ]:
        ids[code] = client.post(
            "/accounts",
            headers=auth_headers,
            json={
                "code": code, "name": name, "type": type_,
                "currency": "USD",
            },
        ).json()["id"]
    resp = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(ids)
    )
    assert resp.status_code == 201, resp.text


# ------------------------------------------------- 2. idempotency under race


def _race_create_entry(session_factory, cash_id, revenue_id, amounts):
    barrier = threading.Barrier(len(amounts))
    results: list = []
    errors: list = []

    def worker(amount):
        db = session_factory()
        try:
            barrier.wait(timeout=10)
            entry, replayed = create_entry(
                db,
                memo="Sale",
                entry_date=date(2026, 12, 1),
                lines=_lines(cash_id, revenue_id, amount),
                idempotency_key="race-key",
            )
            results.append((entry.id, replayed))
        except LedgerError as exc:
            errors.append(exc)
        finally:
            db.close()

    threads = [threading.Thread(target=worker, args=(a,)) for a in amounts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return results, errors


def test_concurrent_same_key_same_payload_replays_winner(tmp_path):
    engine = _file_engine(tmp_path)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    cash_id, revenue_id = _chart(session_factory)

    results, errors = _race_create_entry(
        session_factory, cash_id, revenue_id, [10_000] * 8
    )

    assert errors == []
    assert len(results) == 8
    assert len({entry_id for entry_id, _ in results}) == 1
    assert sum(1 for _, replayed in results if not replayed) == 1
    assert sum(1 for _, replayed in results if replayed) == 7
    db = session_factory()
    try:
        assert len(db.scalars(select(JournalEntry)).all()) == 1
    finally:
        db.close()


def test_concurrent_same_key_different_payload_conflicts(tmp_path):
    engine = _file_engine(tmp_path)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    cash_id, revenue_id = _chart(session_factory)

    results, errors = _race_create_entry(
        session_factory, cash_id, revenue_id, [10_000, 9_999]
    )

    assert len(results) == 1
    assert len(errors) == 1
    assert errors[0].status_code == 409


# ------------------------------------------------------- 3. DB immutability


def test_posted_entry_and_lines_immutable_in_db(tmp_path):
    engine = _file_engine(tmp_path)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    cash_id, revenue_id = _chart(session_factory)
    db = session_factory()
    entry, _ = create_entry(
        db, memo="Sale", entry_date=date(2026, 12, 1),
        lines=_lines(cash_id, revenue_id),
    )
    post_entry(db, entry.id)
    entry_id = entry.id
    line_id = entry.lines[0].id
    db.close()

    attempts = [
        ("UPDATE journal_entries SET memo='tampered' WHERE id=:id",
         {"id": entry_id}),
        ("UPDATE journal_entries SET status='draft' WHERE id=:id",
         {"id": entry_id}),
        ("DELETE FROM journal_entries WHERE id=:id", {"id": entry_id}),
        ("UPDATE journal_lines SET debit_cents=1 WHERE id=:id",
         {"id": line_id}),
        ("DELETE FROM journal_lines WHERE id=:id", {"id": line_id}),
        (
            "INSERT INTO journal_lines (id, entry_id, account_id, "
            "debit_cents, credit_cents, memo, position) VALUES "
            "('x', :entry_id, :account_id, 1, 0, NULL, 99)",
            {"entry_id": entry_id, "account_id": cash_id},
        ),
    ]
    for sql, params in attempts:
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text(sql), params)

    # The legal transition still works: reversal flips posted -> reversed.
    db = session_factory()
    reversal = reverse_entry(db, entry_id, entry_date=date(2026, 12, 2))
    assert reversal.status.value == "posted"
    original = db.get(JournalEntry, entry_id)
    assert original.status.value == "reversed"
    db.close()

    # And a reversed entry accepts no further update at all.
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text("UPDATE journal_entries SET memo='x' WHERE id=:id"),
            {"id": entry_id},
        )


def test_draft_entry_still_deletable_in_db(tmp_path):
    engine = _file_engine(tmp_path)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    cash_id, revenue_id = _chart(session_factory)
    db = session_factory()
    entry, _ = create_entry(
        db, memo="Draft", entry_date=date(2026, 12, 1),
        lines=_lines(cash_id, revenue_id),
    )
    entry_id = entry.id
    db.delete(entry)
    db.commit()
    assert db.get(JournalEntry, entry_id) is None
    db.close()


# --------------------------------------------------- 4. trial balance split


def test_trial_balance_grouped_by_currency(client, auth_headers, accounts):
    brl_id = client.post(
        "/entries", headers=auth_headers, json=balanced_entry(accounts)
    ).json()["id"]
    client.post(f"/entries/{brl_id}/post", headers=auth_headers)

    usd = {}
    for code, name, type_ in [
        ("1000", "Cash USD", "asset"),
        ("4000", "Revenue USD", "income"),
    ]:
        usd[code] = client.post(
            "/accounts",
            headers=auth_headers,
            json={
                "code": code, "name": name, "type": type_,
                "currency": "USD",
            },
        ).json()["id"]
    usd_id = client.post(
        "/entries",
        headers=auth_headers,
        json=balanced_entry(usd, amount=5_000),
    ).json()["id"]
    client.post(f"/entries/{usd_id}/post", headers=auth_headers)

    body = client.get("/trial-balance", headers=auth_headers).json()
    assert body["balanced"] is True
    assert body["currencies"] == [
        {
            "currency": "BRL",
            "total_debit_cents": 10_000,
            "total_credit_cents": 10_000,
            "balanced": True,
        },
        {
            "currency": "USD",
            "total_debit_cents": 5_000,
            "total_credit_cents": 5_000,
            "balanced": True,
        },
    ]


# ------------------------------------------------- 5. period overlap race


def test_concurrent_overlapping_periods_only_one_wins(tmp_path):
    engine = _file_engine(tmp_path)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    barrier = threading.Barrier(4)
    results: list = []
    errors: list = []

    def worker(index):
        db = session_factory()
        try:
            barrier.wait(timeout=10)
            period = create_period(
                db,
                label=f"2026-12-{index}",
                start_date=date(2026, 12, 1),
                end_date=date(2026, 12, 31),
            )
            results.append(period.id)
        except LedgerError as exc:
            errors.append(exc)
        finally:
            db.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert len(results) == 1
    assert len(errors) == 3
    assert all(exc.status_code == 409 for exc in errors)
    assert all("overlaps" in exc.message for exc in errors)


def test_period_overlap_blocked_by_db_trigger(tmp_path):
    engine = _file_engine(tmp_path)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO accounting_periods "
                "(id, label, start_date, end_date, closed_at, created_at) "
                "VALUES ('p1', '2026-12', '2026-12-01', '2026-12-31', "
                "NULL, '2026-12-01 00:00:00')"
            )
        )
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO accounting_periods "
                "(id, label, start_date, end_date, closed_at, created_at) "
                "VALUES ('p2', 'overlap', '2026-12-15', '2027-01-15', "
                "NULL, '2026-12-01 00:00:00')"
            )
        )


# --------------------------------------------- PostgreSQL (CI proves this)


def _postgres_url() -> str | None:
    url = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL", "")
    return url if url.startswith("postgresql") else None


@pytest.mark.skipif(
    _postgres_url() is None,
    reason="needs PostgreSQL (TEST_DATABASE_URL or DATABASE_URL); "
    "in CI the migrated database is used",
)
def test_postgres_guards_and_idempotency_race():
    engine = create_engine(_postgres_url())
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:8]
    db = session_factory()
    cash = create_account(
        db, code=f"C{suffix}", name="Cash", type_=AccountType.asset,
        currency="BRL",
    )
    revenue = create_account(
        db, code=f"R{suffix}", name="Revenue", type_=AccountType.income,
        currency="BRL",
    )
    cash_id, revenue_id = cash.id, revenue.id
    db.close()

    # Idempotency race against the real unique constraint.
    barrier = threading.Barrier(4)
    results: list = []
    errors: list = []

    def worker():
        session = session_factory()
        try:
            barrier.wait(timeout=10)
            entry, replayed = create_entry(
                session,
                memo="Sale",
                entry_date=date(2026, 12, 1),
                lines=_lines(cash_id, revenue_id),
                idempotency_key=f"race-{suffix}",
            )
            results.append((entry.id, replayed))
        except LedgerError as exc:
            errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == []
    assert len({entry_id for entry_id, _ in results}) == 1
    assert sum(1 for _, replayed in results if not replayed) == 1

    # Immutability triggers on a posted entry.
    entry_id = results[0][0]
    db = session_factory()
    post_entry(db, entry_id)
    db.close()
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text("UPDATE journal_entries SET memo='tampered' WHERE id=:id"),
            {"id": entry_id},
        )
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text("DELETE FROM journal_lines WHERE entry_id=:id"),
            {"id": entry_id},
        )

    # Exclusion constraint on overlapping periods.
    year = 4000 + (uuid.uuid4().int % 4000)
    db = session_factory()
    create_period(
        db, label=f"P{suffix}", start_date=date(year, 1, 1),
        end_date=date(year, 1, 31),
    )
    db.close()
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO accounting_periods "
                "(id, label, start_date, end_date, closed_at, created_at) "
                "VALUES (:id, :label, :start, :end, NULL, now())"
            ),
            {
                "id": str(uuid.uuid4()),
                "label": f"Q{suffix}",
                "start": date(year, 1, 15),
                "end": date(year, 2, 15),
            },
        )
